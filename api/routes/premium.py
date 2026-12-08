"""Premium $9 review endpoints. All return 404 unless PREMIUM_CHECKOUT_ENABLED=1."""
from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from api.services.document_service import prepare_documents
from api.services.premium_checkout import (CheckoutConfig, CheckoutError, PayPalClient, analysis_digest,
                                           issue_delivery_token, order_matches_digest, read_delivery_token,
                                           verify_paid_order)
from api.services.premium_report_service import build_premium_review_plan, generate_premium_report_for_documents
from resume_screener.models import AnalysisMode

router = APIRouter()
ORDER_ID_RE = re.compile(r"^[A-Z0-9]{8,64}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{32}$")
PREVIEW_ITEMS = 2


def get_config() -> CheckoutConfig:
    return CheckoutConfig.from_env()


_CLIENTS: dict[tuple, PayPalClient] = {}


def get_paypal(cfg: CheckoutConfig = Depends(get_config)) -> PayPalClient:
    key = (cfg.env, cfg.client_id)
    if key not in _CLIENTS:  # one pooled HTTP client and cached OAuth token per credential set
        _CLIENTS[key] = PayPalClient(cfg)
    return _CLIENTS[key]


def _enabled(cfg: CheckoutConfig) -> None:
    if not cfg.enabled:
        raise CheckoutError(404, "NOT_FOUND", "Not found.")


def _err(e: CheckoutError) -> JSONResponse:
    return JSONResponse(status_code=e.status, content={"error": {"code": e.code, "message": e.message}},
                        headers={"Cache-Control": "no-store"})


async def _documents(mode, resume_text, jd_text, resumes, jd_file):
    docs = await prepare_documents(resumes or [], jd_file, resume_text, jd_text)
    if len(docs.resumes) != 1:
        raise CheckoutError(400, "ONE_RESUME_ONLY", "The premium review covers exactly one résumé. Analyze one résumé at a time.")
    return docs, [d.text for d in docs.resumes], docs.job_description.text


@router.post("/premium/preview")
async def preview(
    analysis_mode: Annotated[AnalysisMode, Form()] = AnalysisMode.SKILLS_FOCUSED,
    resume_text: Annotated[str, Form()] = "",
    job_description_text: Annotated[str, Form()] = "",
    resumes: Annotated[list[UploadFile] | None, File()] = None,
    job_description_file: Annotated[UploadFile | None, File()] = None,
    cfg: CheckoutConfig = Depends(get_config),
):
    try:
        _enabled(cfg)
        docs, rtexts, jd = await _documents(analysis_mode, resume_text, job_description_text, resumes, job_description_file)
        plan = await run_in_threadpool(build_premium_review_plan, docs, analysis_mode)
        if not plan.actionable:
            raise CheckoutError(422, "NOT_USEFUL_FOR_THIS_JOB",
                                "This job description has no recognizable skills, tools or credentials to review, so the "
                                "premium review would add nothing. The free scan is all you need here.")
        return JSONResponse({
            "analysis_digest": analysis_digest(cfg, analysis_mode.value, rtexts, jd),
            "price_usd": "9.00",
            "priority_items_total": len(plan.priority_review_items),
            "priority_items_preview": list(plan.priority_review_items[:PREVIEW_ITEMS]),
            "strength_items_total": len(plan.represented_strength_items),
            "sandbox": cfg.env == "sandbox",
            "support_email": cfg.support_email,
        }, headers={"Cache-Control": "no-store"})
    except CheckoutError as e:
        return _err(e)


@router.post("/premium/order")
async def order(analysis_digest_: Annotated[str, Form(alias="analysis_digest")],
                cfg: CheckoutConfig = Depends(get_config), paypal: PayPalClient = Depends(get_paypal)):
    try:
        _enabled(cfg)
        if not DIGEST_RE.fullmatch(analysis_digest_):
            raise CheckoutError(400, "BAD_REQUEST", "Run the free analysis first.")
        return JSONResponse(await run_in_threadpool(paypal.create_order, analysis_digest_), headers={"Cache-Control": "no-store"})
    except CheckoutError as e:
        return _err(e)


@router.post("/premium/capture")
async def capture(order_id: Annotated[str, Form()], analysis_digest_: Annotated[str, Form(alias="analysis_digest")],
                  cfg: CheckoutConfig = Depends(get_config), paypal: PayPalClient = Depends(get_paypal)):
    try:
        _enabled(cfg)
        if not ORDER_ID_RE.fullmatch(order_id) or not DIGEST_RE.fullmatch(analysis_digest_):
            raise CheckoutError(400, "BAD_REQUEST", "Invalid payment reference.")
        # Check the order belongs to these documents BEFORE charging it, so an approved order cannot be
        # captured by someone who submits a different analysis.
        before = await run_in_threadpool(paypal.get_order, order_id)
        if not order_matches_digest(before, analysis_digest_):
            raise CheckoutError(403, "WRONG_ANALYSIS", "This payment belongs to different documents.")
        result = await run_in_threadpool(paypal.capture_and_fetch, order_id)
        verify_paid_order(result, analysis_digest_)
        return JSONResponse({"delivery_token": issue_delivery_token(cfg, order_id, analysis_digest_)},
                            headers={"Cache-Control": "no-store"})
    except CheckoutError as e:
        return _err(e)


@router.post("/premium/report", response_class=Response)
async def report(
    delivery_token: Annotated[str, Form()],
    analysis_mode: Annotated[AnalysisMode, Form()] = AnalysisMode.SKILLS_FOCUSED,
    resume_text: Annotated[str, Form()] = "",
    job_description_text: Annotated[str, Form()] = "",
    resumes: Annotated[list[UploadFile] | None, File()] = None,
    job_description_file: Annotated[UploadFile | None, File()] = None,
    cfg: CheckoutConfig = Depends(get_config),
    paypal: PayPalClient = Depends(get_paypal),
):
    try:
        _enabled(cfg)
        claims = read_delivery_token(cfg, delivery_token)
        docs, rtexts, jd = await _documents(analysis_mode, resume_text, job_description_text, resumes, job_description_file)
        if analysis_digest(cfg, analysis_mode.value, rtexts, jd) != claims["d"]:
            raise CheckoutError(403, "WRONG_ANALYSIS", "These documents differ from the ones you paid for.")
        order = await run_in_threadpool(paypal.get_order, claims["o"])
        verify_paid_order(order, claims["d"])  # refunded or reversed payments are refused here
        pdf = await run_in_threadpool(generate_premium_report_for_documents, docs, analysis_mode)
        return Response(content=pdf, media_type="application/pdf", headers={
            "Content-Disposition": 'attachment; filename="premium-tailored-resume-review.pdf"',
            "Cache-Control": "no-store"})
    except CheckoutError as e:
        return _err(e)
