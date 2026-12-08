"""Internal deterministic fulfillment for the preregistered $9 premium review.

This module is deliberately not wired to a public endpoint. It prepares a
meaningfully richer, evidence-backed PDF artifact so payment activation is not
followed by a second product-readiness bottleneck.

No LLM, external request, durable résumé storage, or inferred credential claim
is used. Missing JD concepts are framed as review prompts only: the customer
must add them only when truthfully supported by their background.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from api.services.analysis_service import analyze_documents
from api.services.document_service import PreparedDocuments
from api.services.evidence_service import build_v2_response
from resume_screener.models import AnalysisMode
from resume_screener.reporting import generate_pdf_report
from resume_screener.sections import detect_sections


PREMIUM_REPORT_SCHEMA = "RKS_PREMIUM_TAILORED_REVIEW_V1"
MAX_PRIORITY_ITEMS = 12
MAX_STRENGTH_ITEMS = 12
MAX_DIAGNOSTIC_ITEMS = 8

# Review-output hygiene only. Never change the underlying lexical analysis or
# its numerical score. These exact words describe filenames, sample fixtures
# and document section headings rather than substantiated job skills.
_DOCUMENT_LABEL_TERMS = frozenset({
    "fictional", "not", "real", "sample",
    "job", "posting", "vacancy",
    "skills", "experience", "projects", "responsibilities",
})


def _meaningful_report_term(value: str) -> bool:
    """Suppress generic document labels in paid evidence summaries.

    Technical terms, including all other uncategorized terms, must remain
    visible. This is intentionally a narrow exact-match list, not a heuristic
    pretending to know which qualifications matter to a recruiter.
    """
    term=str(value).strip()
    return len(term)>1 and term.casefold() not in _DOCUMENT_LABEL_TERMS


@dataclass(frozen=True)
class PremiumReviewPlan:
    schema: str
    analysis_mode: str
    coverage_label: str
    coverage_score: float | int | None
    priority_review_items: tuple[str, ...]
    represented_strength_items: tuple[str, ...]
    diagnostic_items: tuple[str, ...]
    guardrails: tuple[str, ...]
    readiness_items: tuple[str, ...] = field(default=())
    acted_on_terms: frozenset = field(default=frozenset())
    actionable: bool = True  # False: nothing categorized to review, so the review must not be sold
    bullet_templates: tuple[str, ...] = field(default=())
    improvement_sequence: tuple[str, ...] = field(default=())


def _findings(payload: dict) -> list[dict]:
    """Findings the premium report acts on: categorized skills, tools and credentials only. Uncategorized words
    (job-title words, "under", "cheerful") are noise for a paying customer and are never turned into priorities."""
    findings=[f for f in (payload.get("findings") if isinstance(payload.get("findings"),list) else []) if isinstance(f,dict)]
    return [f for f in findings if str(f.get("category") or "Uncategorized")!="Uncategorized"]


def _borrow_categories(payload: dict, documents: PreparedDocuments, analysis_mode: AnalysisMode) -> None:
    """Full-lexical findings carry no category. Label them from the skills-focused classifier so the premium review
    can still tell real skills (SQL, MATLAB) from ordinary words, without changing the free analysis."""
    findings=[f for f in (payload.get("findings") or []) if isinstance(f,dict)]
    if not findings or any(f.get("category") for f in findings) or analysis_mode==AnalysisMode.SKILLS_FOCUSED:
        return
    skills=build_v2_response(documents,AnalysisMode.SKILLS_FOCUSED,
                             analyze_documents(documents,AnalysisMode.SKILLS_FOCUSED)).model_dump(mode="json")
    known={str(f.get("display_term") or "").strip().lower():f.get("category")
           for f in (skills.get("findings") or []) if isinstance(f,dict) and f.get("category")}
    for f in findings:
        f["category"]=known.get(str(f.get("display_term") or "").strip().lower())


def _section_label(evidence: dict) -> str:
    section=evidence.get("source_section")
    if not isinstance(section,dict):
        return "section not detected"
    normalized=section.get("normalized_type")
    raw=section.get("raw_heading")
    if normalized:
        return str(normalized)
    if raw:
        return str(raw)
    return "section not detected"


def _where(evidence: dict) -> str:
    label=_section_label(evidence)
    return "" if label=="section not detected" else f" (under {label})"


def _first_evidence(finding: dict, source_document: str) -> dict | None:
    evidence=finding.get("evidence") if isinstance(finding.get("evidence"),list) else []
    return next(
        (
            row for row in evidence
            if isinstance(row,dict) and row.get("source_document")==source_document
        ),
        None,
    )


def _priority_items(payload: dict) -> tuple[str, ...]:
    findings=_findings(payload)
    rows=[]
    for finding in findings:
        if not isinstance(finding,dict) or finding.get("status")!="missing":
            continue
        display=str(finding.get("display_term") or "").strip()
        if not _meaningful_report_term(display):
            continue
        category=str(finding.get("category") or "Uncategorized")
        jd=_first_evidence(finding,"job_description")
        surface=str((jd or {}).get("matched_surface") or display).strip()
        rows.append(
            f'"{display}" ({category}): the job description asks for "{surface}"{_where(jd or {})}. '
            "Add concrete résumé evidence only if it truthfully matches your experience; otherwise leave it absent."
        )
        if len(rows)>=MAX_PRIORITY_ITEMS:
            break
    if not rows:
        rows.append(
            "No actionable priority terms remained after omitting generic document labels. "
            "The full lexical result remains available; do not add keywords merely to increase a score."
        )
    return tuple(rows)


def _strength_items(payload: dict) -> tuple[str, ...]:
    findings=_findings(payload)
    rows=[]
    for finding in findings:
        if not isinstance(finding,dict) or finding.get("status")!="matched":
            continue
        display=str(finding.get("display_term") or "").strip()
        if not _meaningful_report_term(display):
            continue
        resume=_first_evidence(finding,"resume")
        if not resume:
            continue
        surface=str(resume.get("matched_surface") or display).strip()
        method=str(finding.get("match_method") or "deterministic match")
        rows.append(
            f'"{display}" appears in your résumé{_where(resume)} as "{surface}" '
            f"({method.replace('_',' ')} match)."
        )
        if len(rows)>=MAX_STRENGTH_ITEMS:
            break
    if not rows:
        rows.append("No meaningful represented terms remained after omitting generic document labels.")
    return tuple(rows)


def _diagnostic_items(payload: dict) -> tuple[str, ...]:
    diagnostics=payload.get("diagnostics") if isinstance(payload.get("diagnostics"),list) else []
    rows=[]
    for item in diagnostics:
        if not isinstance(item,dict):
            continue
        status=str(item.get("status") or "")
        if status not in {"review","unavailable"}:
            continue
        message=str(item.get("message") or "").strip()
        if message:
            rows.append(f"{'Check' if status=='review' else 'Note'}: {message}")
        if len(rows)>=MAX_DIAGNOSTIC_ITEMS:
            break
    if not rows:
        rows.append("No deterministic review/unavailable diagnostics were returned.")
    return tuple(rows)


_EMAIL=re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE=re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
_PROFILE=re.compile(r"(linkedin\.com/|github\.com/)",re.I)
_CORE_SECTIONS=("experience","education","skills")
# A number that measures something: %, $, or a figure that is not a bare year such as 2026.
_MEASURE=re.compile(r"[%$]|\b(?!(?:19|20)\d{2}\b)\d+(?:[.,]\d+)?\b")
MAX_BULLET_TEMPLATES=5


def _readiness_items(documents: PreparedDocuments) -> tuple[str, ...]:
    """Facts observed in the résumé text only. Nothing here is a hiring prediction."""
    rows=[]
    for i,doc in enumerate(documents.resumes):
        text=doc.text or ""
        found={s.normalized_type for s in detect_sections(doc,f"resume-{i}")}
        prefix="" if len(documents.resumes)==1 else f"{doc.source_name}: "
        contact=[n for n,ok in (("email address",_EMAIL.search(text)),("phone number",_PHONE.search(text)),
                                ("LinkedIn or GitHub link",_PROFILE.search(text))) if ok]
        missing=[n for n in ("email address","phone number") if n not in contact]
        rows.append(prefix+("[ok] Contact: found "+", ".join(contact)+"." if not missing else
                            "[check] Contact: no "+" or ".join(missing)+" found in the text. Recruiters need a way to reach you."))
        absent=[s for s in _CORE_SECTIONS if s not in found]
        rows.append(prefix+("[ok] Headings found for experience, education and skills." if not absent else
                            "[check] No heading detected for "+", ".join(absent)+". Clear headings such as \"Experience\" help both people and applicant-tracking software find each part."))
        lines=[ln.strip(" -*\u2022\t") for ln in text.splitlines()]
        statements=[ln for ln in lines if len(ln.split())>=6]
        if statements:
            numbered=sum(1 for ln in statements if _MEASURE.search(ln))
            rows.append(prefix+f"[{'ok' if numbered*2>=len(statements) else 'check'}] Measurable detail: {numbered} of {len(statements)} "
                        "descriptive lines contain a number (count, %, time, size). Add numbers only where you know them.")
        n=len(text.split())
        rows.append(prefix+f"[info] Length: about {n} word{'' if n==1 else 's'}.")
    return tuple(rows)


def _bullet_templates(payload: dict) -> tuple[str, ...]:
    """Fill-in-the-blank prompts for the top missing terms. They never state experience the person has not given."""
    findings=_findings(payload)
    rows=[]
    for finding in findings:
        if not isinstance(finding,dict) or finding.get("status")=="matched":
            continue
        display=str(finding.get("display_term") or "").strip()
        if not _meaningful_report_term(display):
            continue
        rows.append(f'Only if you have really used {display}: "[What you did] using {display} to [purpose], '
                    f'[result, with a number if you know it]." Otherwise leave {display} out.')
        if len(rows)>=MAX_BULLET_TEMPLATES:
            break
    return tuple(rows)


def _improvement_sequence(readiness: tuple[str, ...], priority: tuple[str, ...]) -> tuple[str, ...]:
    steps=[]
    if any("[check] Contact" in r for r in readiness):
        steps.append("Add the missing contact details at the top (see Application Readiness).")
    if any("[check] No heading" in r for r in readiness):
        steps.append("Add clear section headings for any missing core section.")
    if priority and not priority[0].startswith("No actionable"):
        steps.append(f"Go through the {len(priority)} priority term(s) in the Priority Review Checklist; add evidence only for the ones that are true for you.")
    if any("[check] Measurable" in r for r in readiness):
        steps.append("Add a number (scale, frequency, result) to the lines where you know it.")
    steps.append("Re-run the free scan on your updated résumé to check the new coverage.")
    return tuple(f"{i}. {s}" for i,s in enumerate(steps,1))


def build_premium_review_plan(
    documents: PreparedDocuments,
    analysis_mode: AnalysisMode,
) -> PremiumReviewPlan:
    analysis=analyze_documents(documents,analysis_mode)
    evidence=build_v2_response(documents,analysis_mode,analysis)
    payload=evidence.model_dump(mode="json")
    _borrow_categories(payload,documents,analysis_mode)
    priority=_priority_items(payload)
    readiness=_readiness_items(documents)
    return PremiumReviewPlan(
        schema=PREMIUM_REPORT_SCHEMA,
        analysis_mode=analysis_mode.value,
        coverage_label=analysis.coverage.label,
        coverage_score=analysis.coverage.score,
        priority_review_items=priority,
        represented_strength_items=_strength_items(payload),
        diagnostic_items=_diagnostic_items(payload),
        guardrails=(
            "This is a deterministic lexical/coverage review, not a hiring or ATS-performance prediction.",
            "Never add a skill, credential, tool, responsibility, or result that is not true.",
            "Missing JD concepts are review prompts, not instructions to keyword-stuff.",
            "The service does not retain résumé/JD text after the request lifecycle.",
        ),
        readiness_items=readiness,
        actionable=bool(_findings(payload)),
        acted_on_terms=frozenset(str(f.get("display_term") or "").strip().lower() for f in _findings(payload)),
        bullet_templates=_bullet_templates(payload),
        improvement_sequence=_improvement_sequence(readiness,priority),
    )


def generate_premium_report_for_documents(
    documents: PreparedDocuments,
    analysis_mode: AnalysisMode,
    sample_notice: str | None = None,
) -> bytes:
    """Generate the internal premium fulfillment artifact from request-scoped data."""
    analysis=analyze_documents(documents,analysis_mode)
    plan=build_premium_review_plan(documents,analysis_mode)
    # Only the premium presentation is curated. The underlying analysis,
    # evidence findings, scoring and free endpoint remain unchanged.
    keep=lambda t: _meaningful_report_term(t) and (not plan.acted_on_terms or t.strip().lower() in plan.acted_on_terms)
    matched=[item.term for item in analysis.matched_terms if keep(item.term)]
    missing=[item.term for item in analysis.missing_terms if keep(item.term)]
    score=(
        "N/A"
        if plan.coverage_score is None
        else f"{float(plan.coverage_score):.1f}%"
    )
    return generate_pdf_report(
        set(matched),
        missing,
        analysis_mode=analysis_mode.value,
        ordered_matched_keywords=matched,
        report_title="Premium Tailored Resume Review",
        matched_label="Already covered in your résumé",
        missing_label="In the job description, not found in your résumé",
        plain_term_lists=True,
        additional_sections=([("Sample Notice",[sample_notice])] if sample_notice else [])+[
            (
                "Premium Coverage Snapshot",
                [
                    f"{plan.coverage_label}: {score}",
                    f"Report version: {plan.schema}",
                    "This report omits common document labels from visible terms; the coverage score still reflects the original unfiltered lexical analysis.",
                    "The premium checklist adds evidence-backed prioritization; no qualification or ATS outcome is inferred.",
                ],
            ),
            ("Your Improvement Plan",list(plan.improvement_sequence)),
            ("Application Readiness",list(plan.readiness_items)),
            ("Priority Review Checklist",list(plan.priority_review_items)),
            ("Bullet Templates (fill in only what is true)",list(plan.bullet_templates) or ["No missing priority terms to draft for."]),
            ("Represented Strength Evidence",list(plan.represented_strength_items)),
            ("Factual Diagnostics",list(plan.diagnostic_items)),
            ("Tailoring Guardrails",list(plan.guardrails)),
        ],
    )
