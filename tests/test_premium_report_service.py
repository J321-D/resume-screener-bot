"""Tests for internal-only deterministic premium fulfillment."""

from __future__ import annotations

import fitz
from fastapi.testclient import TestClient

from api.main import app
from api.services.document_service import PreparedDocuments
from api.services.premium_report_service import (
    PREMIUM_REPORT_SCHEMA,
    build_premium_review_plan,
    generate_premium_report_for_documents,
)
from resume_screener.models import AnalysisMode, ExtractedDocument


def _documents() -> PreparedDocuments:
    return PreparedDocuments(
        resumes=[
            ExtractedDocument(
                text=(
                    "SKILLS\nPython quality control\n\n"
                    "EXPERIENCE\nBuilt Python validation tools"
                ),
                source_name="resume.txt",
                media_type="text/plain",
            )
        ],
        job_description=ExtractedDocument(
            text=(
                "SKILLS\nPython quality control SQL\n\n"
                "EXPERIENCE\nprocess validation technology transfer"
            ),
            source_name="job.txt",
            media_type="text/plain",
        ),
        resume_label="resume.txt",
        input_mode="files",
        warnings=[],
    )


def _pdf_text(data: bytes) -> str:
    with fitz.open(stream=data,filetype="pdf") as document:
        return " ".join(" ".join(page.get_text().split()) for page in document)


def test_premium_plan_is_evidence_backed_and_truthfulness_bounded():
    plan=build_premium_review_plan(_documents(),AnalysisMode.SKILLS_FOCUSED)

    assert plan.schema==PREMIUM_REPORT_SCHEMA
    assert plan.coverage_label=="Categorized Keyword Coverage"
    assert any("SQL" in row for row in plan.priority_review_items)
    assert any("quality control" in row.lower() for row in plan.represented_strength_items)
    assert all("truthfully" in row or "No missing" in row for row in plan.priority_review_items)
    assert any("Never add a skill" in row for row in plan.guardrails)
    assert any("keyword-stuff" in row for row in plan.guardrails)


def test_premium_pdf_contains_real_differentiated_fulfillment_sections():
    pdf=generate_premium_report_for_documents(
        _documents(),AnalysisMode.SKILLS_FOCUSED
    )
    assert pdf.startswith(b"%PDF-")
    text=_pdf_text(pdf)

    assert "Premium Tailored Resume Review" in text
    assert "Premium Coverage Snapshot:" in text
    assert "Priority Review Checklist:" in text
    assert "Represented Strength Evidence:" in text
    assert "Factual Diagnostics:" in text
    assert "Tailoring Guardrails:" in text
    assert PREMIUM_REPORT_SCHEMA in text
    assert "SQL" in text
    assert "Never add a skill" in text
    assert "not a hiring or ATS-performance prediction" in text


def test_premium_plan_does_not_invent_missing_resume_evidence():
    plan=build_premium_review_plan(
        PreparedDocuments(
            resumes=[ExtractedDocument(text="Python",source_name="r.txt")],
            job_description=ExtractedDocument(
                text="Python SQL MATLAB",source_name="j.txt"
            ),
            resume_label="r.txt",
            input_mode="pasted_text",
            warnings=[],
        ),
        AnalysisMode.FULL_LEXICAL,
    )

    joined=" ".join(plan.priority_review_items)
    assert "SQL" in joined and "MATLAB" in joined
    assert "Add concrete résumé evidence only if it truthfully matches your experience" in joined
    assert "represented in résumé" not in joined.lower()


def test_premium_fulfillment_is_unreachable_unless_checkout_is_enabled(monkeypatch):
    # The checkout gate is now connected (api/routes/premium.py), but every premium
    # endpoint must answer 404 unless PREMIUM_CHECKOUT_ENABLED=1 is set explicitly.
    monkeypatch.delenv("PREMIUM_CHECKOUT_ENABLED", raising=False)
    client=TestClient(app)
    paths=set(client.get("/openapi.json").json()["paths"])
    assert "/api/v1/report" in paths
    premium=sorted(p for p in paths if "premium" in p.lower())
    assert premium == ["/api/v1/premium/capture", "/api/v1/premium/order",
                       "/api/v1/premium/preview", "/api/v1/premium/recover",
                       "/api/v1/premium/report"]
    for path in premium:
        assert client.post(path, data={"analysis_digest":"0"*32,"order_id":"ORDER0001",
                                        "delivery_token":"x"}).status_code == 404


def test_premium_report_uses_no_storage_or_external_provider_contract():
    # The internal service is a pure request-scoped transformation: this is an
    # explicit contract test against accidental future checkout/network coupling.
    import inspect
    import api.services.premium_report_service as premium

    source=inspect.getsource(premium)
    forbidden=(
        "requests.",
        "urllib.",
        "httpx.",
        "openai",
        "anthropic",
        "sqlite3",
        "write_text(",
        "open(",
    )
    assert all(token not in source for token in forbidden)


def test_premium_filters_fixture_and_document_labels_without_hiding_technical_evidence():
    documents=PreparedDocuments(
        resumes=[ExtractedDocument(text=(
            "FICTIONAL SAMPLE NOT REAL\nSKILLS\nPython cell culture\n"
            "EXPERIENCE\nMeasured cell viability with Python"
        ),source_name="FICTIONAL_resume.txt")],
        job_description=ExtractedDocument(text=(
            "FICTIONAL JOB POSTING VACANCY\nSKILLS\n"
            "Python cell culture GMP CAPA technology transfer process validation"
        ),source_name="FICTIONAL_job.txt"),
        resume_label="FICTIONAL_resume.txt",
        input_mode="pasted_text",warnings=[],
    )
    plan=build_premium_review_plan(documents,AnalysisMode.SKILLS_FOCUSED)
    priority=" ".join(plan.priority_review_items)
    strengths=" ".join(plan.represented_strength_items)
    for noise in ('"JOB"','"POSTING"','"VACANCY"','"FICTIONAL"','"NOT"','"REAL"','"SKILLS"'):
        assert noise not in priority and noise not in strengths
    for technical in ('GMP','CAPA','technology transfer','process validation'):
        assert technical in priority
    assert 'Python' in strengths
    data=generate_premium_report_for_documents(documents,AnalysisMode.SKILLS_FOCUSED)
    text=_pdf_text(data)
    assert 'Premium Tailored Resume Review' in text
    assert 'GMP' in text and 'technology transfer' in text
    assert "'POSTING'" not in text and "'VACANCY'" not in text
    assert 'not a hiring or ATS-performance prediction' in text
    assert 'original unfiltered lexical analysis' in text


def test_document_label_filter_is_exact_and_preserves_uncategorized_technical_terms():
    from api.services.premium_report_service import _meaningful_report_term
    for generic in ('FICTIONAL','job','skills','not','VACANCY'):
        assert not _meaningful_report_term(generic)
    for technical in ('GMP','CAPA','upstream','engineering','process validation',
                      'cell culture','DOE'):
        assert _meaningful_report_term(technical)


def test_premium_pdf_reads_as_plain_language_for_the_customer():
    text=_pdf_text(generate_premium_report_for_documents(_documents(),AnalysisMode.SKILLS_FOCUSED))
    assert "['" not in text and "']" not in text  # no raw Python list syntax
    assert "section not detected" not in text
    assert "UNAVAILABLE:" not in text and "REVIEW:" not in text
    assert "Already covered in your résumé:" in text


def test_readiness_reports_only_observed_facts():
    plan=build_premium_review_plan(_documents(),AnalysisMode.SKILLS_FOCUSED)
    joined=" ".join(plan.readiness_items)
    assert "[check] Contact" in joined  # the sample résumé has no email or phone
    assert "Length: about" in joined
    assert plan.improvement_sequence[0].startswith("1. Add the missing contact details")
    assert plan.improvement_sequence[-1].endswith("check the new coverage.")


def test_bullet_templates_never_assert_experience():
    plan=build_premium_review_plan(_documents(),AnalysisMode.SKILLS_FOCUSED)
    assert plan.bullet_templates and any("SQL" in t for t in plan.bullet_templates)
    for t in plan.bullet_templates:
        assert t.startswith("Only if you have really used") and "Otherwise leave" in t


def test_complete_resume_passes_contact_and_heading_checks():
    docs=_documents()
    docs.resumes[0]=ExtractedDocument(
        text="Ada Example\nada@example.com | (555) 010-0199 | linkedin.com/in/example\n\nEXPERIENCE\n"
             "Built Python validation tools for 3 lines, cutting review time by 20%\n\nEDUCATION\nB.E. Biomedical\n\nSKILLS\nPython",
        source_name="resume.txt",media_type="text/plain")
    joined=" ".join(build_premium_review_plan(docs,AnalysisMode.SKILLS_FOCUSED).readiness_items)
    assert "[ok] Contact" in joined and "[ok] Headings" in joined and "[ok] Measurable" in joined


def test_uncategorized_noise_words_are_not_acted_on():
    import dataclasses
    docs=dataclasses.replace(_documents(),job_description=ExtractedDocument(
        text="Associate Engineer, Development\nSKILLS\nPython quality control SQL GMP\nEXPERIENCE\nPresent results under supervision",
        source_name="job.txt",media_type="text/plain"))
    plan=build_premium_review_plan(docs,AnalysisMode.SKILLS_FOCUSED)
    acted=" ".join(plan.priority_review_items+plan.bullet_templates)
    assert "SQL" in acted
    for noise in ('"Associate"','"Development"','"Present"','"under"','using Associate'):
        assert noise not in acted


def test_readiness_copy_and_measurement_edge_cases():
    import dataclasses
    docs=dataclasses.replace(_documents(),resumes=[ExtractedDocument(
        text="EDUCATION\nB.E. Biomedical Engineering, Example University, graduating in May 2026\nPython",
        source_name="r.txt",media_type="text/plain")])
    joined=" ".join(build_premium_review_plan(docs,AnalysisMode.SKILLS_FOCUSED).readiness_items)
    assert "no an " not in joined and "no a " not in joined and "no email address or phone number" in joined
    assert "0 of 1 descriptive lines" in joined  # a graduation year is not a measurable result
    one=dataclasses.replace(_documents(),resumes=[ExtractedDocument(text="Python",source_name="r.txt")])
    assert "about 1 word." in " ".join(build_premium_review_plan(one,AnalysisMode.SKILLS_FOCUSED).readiness_items)


def test_uncategorized_only_job_is_not_actionable():
    import dataclasses
    docs=dataclasses.replace(_documents(),job_description=ExtractedDocument(
        text="cheerful friendly people person, apply today",source_name="j.txt",media_type="text/plain"))
    plan=build_premium_review_plan(docs,AnalysisMode.SKILLS_FOCUSED)
    assert plan.actionable is False and not plan.bullet_templates
