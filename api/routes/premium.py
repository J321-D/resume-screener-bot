"""Premium $9 review endpoints. All return 404 unless PREMIUM_CHECKOUT_ENABLED=1."""
from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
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


class _RateLimiter:
    """In-process sliding-window limit per client key. One API instance today; behind a load balancer each instance
    limits separately, which only makes the limit looser, never tighter."""

    def __init__(self, limit: int, window_s: float):
        self.limit, self.window_s = limit, window_s
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._last_sweep = 0.0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._last_sweep = 0.0

    def check(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            if now - self._last_sweep >= self.window_s:  # at most once per window: drop keys with no recent hit
                self._hits = {k: q for k, q in self._hits.items() if q and now - q[-1] < self.window_s}
                self._last_sweep = now
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] >= self.window_s:
                q.popleft()
            if len(q) >= self.limit:
                raise CheckoutError(429, "RATE_LIMITED", "Too many payment requests. Wait a few minutes and try again; "
                                    "if you already paid, nothing is lost.")
            q.append(now)


ORDER_LIMIT = _RateLimiter(10, 600)    # new PayPal orders per client per 10 minutes
CAPTURE_LIMIT = _RateLimiter(30, 600)  # capture/recover attempts per client per 10 minutes (each makes up to 3 PayPal calls)
REPORT_LIMIT = _RateLimiter(60, 600)   # report downloads per client per 10 minutes (each re-checks the order with PayPal)
LIMITERS = (ORDER_LIMIT, CAPTURE_LIMIT, REPORT_LIMIT)


def client_key(request: Request, trusted_hops: int | None = None) -> str:
    """The buyer's IP for rate limiting.

    With no proxy (PREMIUM_TRUSTED_PROXY_HOPS=0, the default) it is the socket peer. Behind N trusted proxies that each
    append to X-Forwarded-For, it is the entry N places from the RIGHT: entries further left are client-supplied and
    can be forged, so they are never used. If the header is shorter than N, the peer address is used.
    """
    if trusted_hops is None:
        try:
            trusted_hops = int(os.environ.get("PREMIUM_TRUSTED_PROXY_HOPS", "0"))
        except ValueError:
            trusted_hops = 0  # misconfigured: use the socket peer (one shared bucket fails closed), never a 500
    hops = trusted_hops
    peer = request.client.host if request.client else "unknown"
    if hops <= 0:
        return peer
    # Some proxies add a separate X-Forwarded-For line instead of appending; join every line in order so the
    # client's own (forgeable) line can never be the one counted from the right.
    getlist = getattr(request.headers, "getlist", None)
    lines = getlist("x-forwarded-for") if getlist else [request.headers.get("x-forwarded-for", "")]
    chain = [p.strip() for p in ",".join(lines).split(",") if p.strip()]
    return chain[-hops] if len(chain) >= hops else peer


def _enabled(cfg: CheckoutConfig) -> None:
    if not cfg.enabled:
        raise CheckoutError(404, "NOT_FOUND", "Not found.")


def _err(e: CheckoutError) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if e.status == 429:
        headers["Retry-After"] = "600"
    return JSONResponse(status_code=e.status, content={"error": {"code": e.code, "message": e.message}}, headers=headers)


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
        if not plan.actionable and analysis_mode != AnalysisMode.SKILLS_FOCUSED:
            skills = await run_in_threadpool(build_premium_review_plan, docs, AnalysisMode.SKILLS_FOCUSED)
            if skills.actionable:  # full-lexical splits multi-word skills ("design of experiments") into plain words
                raise CheckoutError(422, "USE_SKILLS_FOCUSED",
                                    "The premium review needs the Skills-focused analysis for this job description: it "
                                    "recognizes multi-word skills such as \"design of experiments\". Switch the analysis "
                                    "mode to Skills-focused and run the free scan again.")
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
async def order(request: Request, analysis_digest_: Annotated[str, Form(alias="analysis_digest")],
                cfg: CheckoutConfig = Depends(get_config), paypal: PayPalClient = Depends(get_paypal)):
    try:
        _enabled(cfg)
        ORDER_LIMIT.check(client_key(request))
        if not DIGEST_RE.fullmatch(analysis_digest_):
            raise CheckoutError(400, "BAD_REQUEST", "Run the free analysis first.")
        return JSONResponse(await run_in_threadpool(paypal.create_order, analysis_digest_), headers={"Cache-Control": "no-store"})
    except CheckoutError as e:
        return _err(e)


async def _capture(cfg: CheckoutConfig, paypal: PayPalClient, order_id: str, digest: str) -> JSONResponse:
    if not ORDER_ID_RE.fullmatch(order_id) or not DIGEST_RE.fullmatch(digest):
        raise CheckoutError(400, "BAD_REQUEST", "Invalid payment reference.")
    # Check the order belongs to these documents BEFORE charging it, so an approved order cannot be
    # captured by someone who submits a different analysis.
    before = await run_in_threadpool(paypal.get_order, order_id)
    if not order_matches_digest(before, digest):
        raise CheckoutError(403, "WRONG_ANALYSIS", "This payment belongs to different documents.")
    result = await run_in_threadpool(paypal.capture_and_fetch, order_id)
    verify_paid_order(result, digest)
    return JSONResponse({"delivery_token": issue_delivery_token(cfg, order_id, digest)},
                        headers={"Cache-Control": "no-store"})


@router.post("/premium/capture")
async def capture(request: Request, order_id: Annotated[str, Form()],
                  analysis_digest_: Annotated[str, Form(alias="analysis_digest")],
                  cfg: CheckoutConfig = Depends(get_config), paypal: PayPalClient = Depends(get_paypal)):
    try:
        _enabled(cfg)
        CAPTURE_LIMIT.check(client_key(request))
        return await _capture(cfg, paypal, order_id, analysis_digest_)
    except CheckoutError as e:
        return _err(e)


@router.post("/premium/recover")
async def recover(
    request: Request,
    order_id: Annotated[str, Form()],
    analysis_mode: Annotated[AnalysisMode, Form()] = AnalysisMode.SKILLS_FOCUSED,
    resume_text: Annotated[str, Form()] = "",
    job_description_text: Annotated[str, Form()] = "",
    resumes: Annotated[list[UploadFile] | None, File()] = None,
    job_description_file: Annotated[UploadFile | None, File()] = None,
    cfg: CheckoutConfig = Depends(get_config),
    paypal: PayPalClient = Depends(get_paypal),
):
    """'Already paid?' and expired-link recovery from the documents themselves, so it never depends on a preview
    (a later taxonomy change cannot strand a buyer). Same ownership check and idempotent capture as /capture."""
    try:
        _enabled(cfg)
        CAPTURE_LIMIT.check(client_key(request))
        _, rtexts, jd = await _documents(analysis_mode, resume_text, job_description_text, resumes, job_description_file)
        return await _capture(cfg, paypal, order_id, analysis_digest(cfg, analysis_mode.value, rtexts, jd))
    except CheckoutError as e:
        return _err(e)


@router.post("/premium/report", response_class=Response)
async def report(
    request: Request,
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
        REPORT_LIMIT.check(client_key(request))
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
