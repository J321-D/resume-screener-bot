"""End-to-end tests of the automated $9 premium flow against a fake PayPal (no network)."""
from __future__ import annotations

import json

import httpx
import contextlib
import inspect
import re as _re
import unittest
from fastapi.testclient import TestClient

from api.main import app
from api.routes import premium as premium_routes
from api.services.premium_checkout import (CheckoutConfig, CheckoutError, PayPalClient, issue_delivery_token,
                                           read_delivery_token, verify_paid_order)

SECRET = "s" * 40
RESUME = "Python MATLAB cell culture bioreactors data analysis statistical analysis aseptic technique"
JD = "Seeking Python, cell culture, bioreactors, DOE, GMP, statistical analysis and aseptic technique."


def cfg(enabled=True, env="sandbox"):
    return CheckoutConfig(enabled, env, "cid", "csecret", SECRET.encode(), "https://x/premium-return", "https://x/", "help@example.com")


FULL_ENV = {"PREMIUM_CHECKOUT_ENABLED": "1", "PREMIUM_SIGNING_SECRET": SECRET, "PAYPAL_CLIENT_ID": "c",
            "PAYPAL_CLIENT_SECRET": "s", "PREMIUM_RETURN_URL": "https://x/r", "PREMIUM_CANCEL_URL": "https://x/",
            "PREMIUM_SUPPORT_EMAIL": "help@example.com"}


class FakePayPal:
    def __init__(self):
        self.orders: dict[str, dict] = {}
        self.paid_invoices: set[str] = set()
        self.n = 0
        self.calls: list[str] = []
        self.minimal_capture = True
        self.fail_next: str | None = None  # "timeout" | "5xx"
        self.oauth_down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if self.fail_next and path.endswith("/capture"):
            kind, self.fail_next = self.fail_next, None
            if kind == "timeout":
                raise httpx.ReadTimeout("simulated", request=request)
            if kind in ("409-after-capture", "401-after-capture"):
                self.handler(request)  # PayPal captured...
                return httpx.Response(int(kind[:3]), json={"details": [{"issue": "UNPROCESSABLE"}]})
            if kind == "5xx-after-capture":
                self.handler(request)  # capture actually happens at PayPal...
                return httpx.Response(503, json={})  # ...but we only see a 503
        assert request.url.host == "api-m.sandbox.paypal.com"
        if path == "/v1/oauth2/token":
            if self.oauth_down:
                return httpx.Response(503, json={})
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 0})
        assert request.headers["Authorization"] == "Bearer tok"
        if path == "/v2/checkout/orders" and request.method == "POST":
            body = json.loads(request.content)
            pu = body["purchase_units"][0]
            assert pu["amount"] == {"currency_code": "USD", "value": "9.00"}
            if pu["invoice_id"] in self.paid_invoices:
                return httpx.Response(422, json={"details": [{"issue": "DUPLICATE_INVOICE_ID"}]})
            self.n += 1
            oid = f"ORDER{self.n:06d}"
            self.orders[oid] = {"id": oid, "status": "PAYER_ACTION_REQUIRED", "invoice": pu["invoice_id"],
                                "custom_id": pu["custom_id"], "approved": False, "capture": None}
            return httpx.Response(201, json={"id": oid, "links": [{"rel": "payer-action", "href": f"https://www.sandbox.paypal.com/checkoutnow?token={oid}"}]})
        oid = path.split("/")[4]
        o = self.orders.get(oid)
        if o is None:
            return httpx.Response(404, json={})
        if path.endswith("/capture"):
            if not o["approved"]:
                return httpx.Response(422, json={"details": [{"issue": "ORDER_NOT_APPROVED"}]})
            if o["capture"] is not None:
                return httpx.Response(422, json={"details": [{"issue": "ORDER_ALREADY_CAPTURED"}]})
            o["capture"] = {"id": f"CAP{oid}", "status": "COMPLETED", "custom_id": o["custom_id"],
                            "amount": {"currency_code": "USD", "value": "9.00"}}
            o["status"] = "COMPLETED"
            self.paid_invoices.add(o["invoice"])
            if self.minimal_capture:  # PayPal's default Prefer: return=minimal response
                return httpx.Response(201, json={"id": oid, "status": "COMPLETED", "links": []})
            return httpx.Response(201, json={"id": oid, "status": "COMPLETED", "purchase_units": [
                {"reference_id": "default", "payments": {"captures": [o["capture"]]}}]})
        return httpx.Response(200, json={"id": oid, "status": o["status"], "purchase_units": [
            {"custom_id": o["custom_id"], "payments": {"captures": [o["capture"]] if o["capture"] else []}}]})


@contextlib.contextmanager
def _raises(exc, match=None):
    """stdlib stand-in for pytest.raises: yields a holder whose .value is the exception."""
    holder = type("Raised", (), {"value": None})()
    try:
        yield holder
    except exc as e:  # noqa: PERF203
        if match and not _re.search(match, str(e)):
            raise AssertionError(f"{e!r} does not match {match!r}")
        holder.value = e
        return
    raise AssertionError(f"{exc.__name__} not raised")


@contextlib.contextmanager
def make_env():
    for limiter in premium_routes.LIMITERS:  # process-wide state; CI runs unittest, so reset here, not in a fixture
        limiter.reset()
    fake = FakePayPal()
    state = {"cfg": cfg()}
    app.dependency_overrides[premium_routes.get_config] = lambda: state["cfg"]
    app.dependency_overrides[premium_routes.get_paypal] = lambda: PayPalClient(
        state["cfg"], httpx.Client(transport=httpx.MockTransport(fake.handler)))
    try:
        yield TestClient(app), fake, state
    finally:
        app.dependency_overrides.clear()


DOCS = {"resume_text": RESUME, "job_description_text": JD, "analysis_mode": "Skills-focused analysis"}


def _buy(client, fake):
    pv = client.post("/api/v1/premium/preview", data=DOCS)
    assert pv.status_code == 200, pv.text
    digest = pv.json()["analysis_digest"]
    od = client.post("/api/v1/premium/order", data={"analysis_digest": digest})
    assert od.status_code == 200, od.text
    oid = od.json()["order_id"]
    fake.orders[oid]["approved"] = True  # buyer approves on paypal.com
    cp = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": digest})
    return pv.json(), oid, cp


def test_disabled_by_default_everywhere(env):
    client, _, state = env
    state["cfg"] = cfg(enabled=False)
    for path in ("preview", "order", "capture", "report"):
        assert client.post(f"/api/v1/premium/{path}", data={**DOCS, "analysis_digest": "0" * 32,
                                                              "order_id": "ORDER000001", "delivery_token": "x"}).status_code == 404


def test_live_requires_explicit_owner_flag():
    live = {**FULL_ENV, "PAYPAL_ENV": "live"}
    assert CheckoutConfig.from_env(live).enabled is False
    assert CheckoutConfig.from_env({**live, "PREMIUM_LIVE_APPROVED": "1"}).enabled is True


def test_sandbox_requires_explicit_non_production_flag():
    sandbox = {**FULL_ENV, "PAYPAL_ENV": "sandbox"}
    assert CheckoutConfig.from_env(sandbox).enabled is False
    assert CheckoutConfig.from_env({**sandbox, "PREMIUM_SANDBOX_ALLOWED": "1"}).enabled is True


def test_enabled_config_must_be_complete_and_disabled_config_never_raises():
    with _raises(RuntimeError, match="PREMIUM_SUPPORT_EMAIL"):
        CheckoutConfig.from_env({**FULL_ENV, "PAYPAL_ENV": "live", "PREMIUM_LIVE_APPROVED": "1", "PREMIUM_SUPPORT_EMAIL": ""})
    with _raises(RuntimeError):
        CheckoutConfig.from_env({**FULL_ENV, "PAYPAL_ENV": "live", "PREMIUM_LIVE_APPROVED": "1", "PREMIUM_SIGNING_SECRET": "short"})
    assert CheckoutConfig.from_env({"PAYPAL_ENV": "bogus"}).enabled is False


def test_full_payment_to_delivery(env):
    client, fake, _ = env
    preview, oid, cp = _buy(client, fake)
    assert preview["price_usd"] == "9.00" and len(preview["priority_items_preview"]) <= 2
    assert "Python" not in json.dumps(preview["analysis_digest"])
    assert cp.status_code == 200, cp.text
    token = cp.json()["delivery_token"]
    rep = client.post("/api/v1/premium/report", data={**DOCS, "delivery_token": token})
    assert rep.status_code == 200 and rep.content[:4] == b"%PDF"
    assert rep.headers["cache-control"] == "no-store"
    again = client.post("/api/v1/premium/report", data={**DOCS, "delivery_token": token})
    assert again.status_code == 200  # idempotent re-download, no second charge


def test_unapproved_order_is_not_charged_or_delivered(env):
    client, fake, _ = env
    pv = client.post("/api/v1/premium/preview", data=DOCS).json()
    oid = client.post("/api/v1/premium/order", data={"analysis_digest": pv["analysis_digest"]}).json()["order_id"]
    cp = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": pv["analysis_digest"]})
    assert cp.status_code == 402 and fake.orders[oid]["capture"] is None


def test_capture_retry_is_idempotent(env):
    client, fake, _ = env
    pv, oid, cp = _buy(client, fake)
    retry = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": pv["analysis_digest"]})
    assert retry.status_code == 200 and sum(1 for o in fake.orders.values() if o["capture"]) == 1


def test_duplicate_purchase_of_same_documents_is_refused(env):
    client, fake, _ = env
    pv, _, cp = _buy(client, fake)
    assert cp.status_code == 200
    second = client.post("/api/v1/premium/order", data={"analysis_digest": pv["analysis_digest"]})
    assert second.status_code == 409 and second.json()["error"]["code"] == "ALREADY_PURCHASED"


def test_payment_cannot_unlock_different_documents(env):
    client, fake, _ = env
    _, _, cp = _buy(client, fake)
    token = cp.json()["delivery_token"]
    other = {**DOCS, "resume_text": RESUME + " GMP"}
    rep = client.post("/api/v1/premium/report", data={**other, "delivery_token": token})
    assert rep.status_code == 403 and rep.json()["error"]["code"] == "WRONG_ANALYSIS"


def test_capture_bound_to_digest(env):
    client, fake, _ = env
    pv = client.post("/api/v1/premium/preview", data=DOCS).json()
    oid = client.post("/api/v1/premium/order", data={"analysis_digest": pv["analysis_digest"]}).json()["order_id"]
    fake.orders[oid]["approved"] = True
    cp = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": "f" * 32})
    assert cp.status_code == 403
    assert fake.orders[oid]["capture"] is None  # refused BEFORE charging, not after


def test_preview_refuses_to_sell_when_nothing_is_reviewable(env):
    client, _, _ = env
    pv = client.post("/api/v1/premium/preview", data={**DOCS, "job_description_text": "cheerful friendly people person, apply today"})
    assert pv.status_code == 422 and pv.json()["error"]["code"] == "NOT_USEFUL_FOR_THIS_JOB"


def test_refunded_payment_stops_delivery(env):
    client, fake, _ = env
    _, oid, cp = _buy(client, fake)
    fake.orders[oid]["capture"]["status"] = "REFUNDED"
    rep = client.post("/api/v1/premium/report", data={**DOCS, "delivery_token": cp.json()["delivery_token"]})
    assert rep.status_code == 402 and rep.json()["error"]["code"] == "PAYMENT_REVERSED"


def test_forged_and_expired_tokens():
    c = cfg()
    tok = issue_delivery_token(c, "ORDER000001", "a" * 32, now=1000)
    with _raises(CheckoutError) as e:
        read_delivery_token(c, tok[:-2] + "AA", now=1000)
    assert e.value.code == "INVALID_TOKEN"
    with _raises(CheckoutError) as e:
        read_delivery_token(c, tok, now=1000 + 8 * 24 * 3600)
    assert e.value.code == "TOKEN_EXPIRED"
    assert read_delivery_token(c, tok, now=1001)["o"] == "ORDER000001"


def test_verify_paid_order_rejects():
    for amount, status, code in [("8.99", "COMPLETED", "WRONG_AMOUNT"), ("9.00", "PENDING", "NOT_PAID"),
                                 ("9.00", "PARTIALLY_REFUNDED", "PAYMENT_REVERSED")]:
        _verify_rejects(amount, status, code)


def _verify_rejects(amount, status, code):
    order = {"status": "COMPLETED", "purchase_units": [{"custom_id": "d" * 32, "payments": {"captures": [
        {"id": "C1", "status": status, "amount": {"currency_code": "USD", "value": amount}}]}}]}
    with _raises(CheckoutError) as e:
        verify_paid_order(order, "d" * 32)
    assert e.value.code == code


def test_no_document_text_reaches_paypal(env):
    client, fake, _ = env
    seen = []
    orig = fake.handler

    def spy(req):
        seen.append(req.content.decode(errors="ignore"))
        return orig(req)
    fake.handler = spy
    app.dependency_overrides[premium_routes.get_paypal] = lambda: PayPalClient(
        cfg(), httpx.Client(transport=httpx.MockTransport(spy)))
    _buy(client, fake)
    assert not any("MATLAB" in s or "bioreactors" in s for s in seen)


def test_minimal_capture_response_still_delivers(env):
    """B1 regression: PayPal's minimal capture response has no custom_id; verification must use GET order."""
    client, fake, _ = env
    assert fake.minimal_capture
    _, oid, cp = _buy(client, fake)
    assert cp.status_code == 200, cp.text
    assert fake.calls[-1] == f"GET /v2/checkout/orders/{oid}"


def test_capture_timeout_reports_unknown_status_and_recovers(env):
    client, fake, _ = env
    pv = client.post("/api/v1/premium/preview", data=DOCS).json()
    oid = client.post("/api/v1/premium/order", data={"analysis_digest": pv["analysis_digest"]}).json()["order_id"]
    fake.orders[oid]["approved"] = True
    fake.fail_next = "timeout"
    first = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": pv["analysis_digest"]})
    assert first.status_code == 503 and first.json()["error"]["code"] == "PAYMENT_STATUS_UNKNOWN"
    assert "not been charged" not in first.json()["error"]["message"]
    again = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": pv["analysis_digest"]})
    assert again.status_code == 200


def test_capture_5xx_after_paypal_captured_still_delivers(env):
    client, fake, _ = env
    pv = client.post("/api/v1/premium/preview", data=DOCS).json()
    oid = client.post("/api/v1/premium/order", data={"analysis_digest": pv["analysis_digest"]}).json()["order_id"]
    fake.orders[oid]["approved"] = True
    fake.fail_next = "5xx-after-capture"
    cp = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": pv["analysis_digest"]})
    assert cp.status_code == 200, cp.text  # authoritative GET shows COMPLETED, so the buyer is served


def test_premium_requires_exactly_one_resume(env):
    client, _, _ = env
    files = [("resumes", ("a.txt", b"Python resume one", "text/plain")), ("resumes", ("b.txt", b"MATLAB resume two", "text/plain"))]
    r = client.post("/api/v1/premium/preview", data={"job_description_text": JD, "analysis_mode": "Skills-focused analysis"}, files=files)
    assert r.status_code == 400 and r.json()["error"]["code"] == "ONE_RESUME_ONLY"


def test_premium_responses_are_no_store(env):
    client, _, _ = env
    assert client.post("/api/v1/premium/preview", data=DOCS).headers["cache-control"] == "no-store"


def test_capture_error_after_paypal_charged_still_delivers_and_never_says_not_charged(env):
    """R1 regression: a 4xx on capture after PayPal actually charged must read the order, not claim 'not charged'."""
    client, fake, _ = env
    for kind in ("409-after-capture", "401-after-capture"):
        fake.paid_invoices.clear()
        pv = client.post("/api/v1/premium/preview", data={**DOCS, "resume_text": RESUME + kind}).json()
        oid = client.post("/api/v1/premium/order", data={"analysis_digest": pv["analysis_digest"]}).json()["order_id"]
        fake.orders[oid]["approved"] = True
        fake.fail_next = kind
        cp = client.post("/api/v1/premium/capture", data={"order_id": oid, "analysis_digest": pv["analysis_digest"]})
        assert cp.status_code == 200, (kind, cp.text)


def test_oauth_outage_after_payment_never_says_not_charged(env):
    client, fake, _ = env
    _, oid, cp = _buy(client, fake)
    fake.oauth_down = True
    rep = client.post("/api/v1/premium/report", data={**DOCS, "delivery_token": cp.json()["delivery_token"]})
    assert rep.status_code == 503 and rep.json()["error"]["code"] == "PAYMENT_STATUS_UNKNOWN"
    assert "not been charged" not in rep.json()["error"]["message"]


class PremiumCheckoutTests(unittest.TestCase):
    """Runs every test_* function above under `python -m unittest` (CI does not install pytest)."""



# --- pre-live round (V11): rate limits, recovery, token environment, mode guidance ---------------------------

def test_order_creation_is_rate_limited_per_ip(env):
    client, _, _ = env
    digest = client.post("/api/v1/premium/preview", data=DOCS).json()["analysis_digest"]
    codes = [client.post("/api/v1/premium/order", data={"analysis_digest": digest}).status_code for _ in range(11)]
    assert codes[0] == 200 and codes[-1] == 429  # the 11th order in 10 minutes is refused
    r = client.post("/api/v1/premium/order", data={"analysis_digest": digest})
    assert r.json()["error"]["code"] == "RATE_LIMITED" and r.headers["retry-after"] == "600"


def test_rate_limiter_forgets_idle_clients():
    from api.routes.premium import _RateLimiter
    lim = _RateLimiter(5, 60)
    for i in range(1000):
        lim.check(f"10.0.{i // 256}.{i % 256}", now=1.0)
    lim.check("x", now=100.0)  # a later window sweeps every key whose last hit is older than the window
    assert len(lim._hits) == 1


def test_client_key_uses_the_trusted_hop_never_the_forgeable_left_entry():
    from types import SimpleNamespace
    from api.routes.premium import client_key
    req = lambda xff, peer="10.9.9.9": SimpleNamespace(client=SimpleNamespace(host=peer), headers={"x-forwarded-for": xff})
    assert client_key(req("1.1.1.1, 203.0.113.7"), trusted_hops=0) == "10.9.9.9"  # no proxy: socket peer
    assert client_key(req("1.1.1.1, 203.0.113.7"), trusted_hops=1) == "203.0.113.7"  # entry our proxy appended
    assert client_key(req("6.6.6.6, 1.1.1.1, 203.0.113.7"), trusted_hops=1) == "203.0.113.7"  # forged prefix ignored
    assert client_key(req(""), trusted_hops=1) == "10.9.9.9"  # header missing: fall back to the peer
    from starlette.datastructures import Headers
    two_lines = SimpleNamespace(client=SimpleNamespace(host="10.9.9.9"),
                                headers=Headers(raw=[(b"x-forwarded-for", b"6.6.6.6"), (b"x-forwarded-for", b"203.0.113.7")]))
    assert client_key(two_lines, trusted_hops=1) == "203.0.113.7"  # a forged first header line is never used
    import os
    os.environ["PREMIUM_TRUSTED_PROXY_HOPS"] = "one"
    try:
        assert client_key(req("6.6.6.6, 203.0.113.7")) == "10.9.9.9"  # bad config: peer, no crash
    finally:
        del os.environ["PREMIUM_TRUSTED_PROXY_HOPS"]


def test_rate_limiter_window_slides():
    from api.routes.premium import _RateLimiter
    lim = _RateLimiter(2, 60)
    lim.check("a", now=0); lim.check("a", now=1)
    with _raises(CheckoutError) as e:
        lim.check("a", now=2)
    assert e.value.code == "RATE_LIMITED"
    lim.check("b", now=2)  # other clients unaffected
    lim.check("a", now=61)  # the oldest hit left the window


def test_recover_issues_a_token_from_the_documents_without_a_preview(env):
    client, fake, _ = env
    _, oid, cp = _buy(client, fake)
    assert cp.status_code == 200
    rc = client.post("/api/v1/premium/recover", data={**DOCS, "order_id": oid})
    assert rc.status_code == 200
    rep = client.post("/api/v1/premium/report", data={**DOCS, "delivery_token": rc.json()["delivery_token"]})
    assert rep.status_code == 200 and rep.content[:4] == b"%PDF"
    other = client.post("/api/v1/premium/recover", data={**DOCS, "job_description_text": "Python GMP", "order_id": oid})
    assert other.status_code == 403  # recovery is bound to the paid documents too


def test_recover_never_charges_an_order_for_other_documents(env):
    client, fake, _ = env
    digest = client.post("/api/v1/premium/preview", data=DOCS).json()["analysis_digest"]
    oid = client.post("/api/v1/premium/order", data={"analysis_digest": digest}).json()["order_id"]
    fake.orders[oid]["approved"] = True
    r = client.post("/api/v1/premium/recover", data={**DOCS, "job_description_text": "Python GMP", "order_id": oid})
    assert r.status_code == 403 and fake.orders[oid]["capture"] is None


def test_sandbox_token_is_refused_by_a_live_deployment():
    tok = issue_delivery_token(cfg(env="sandbox"), "ORDER0001", "a" * 32)
    assert read_delivery_token(cfg(env="sandbox"), tok)["e"] == "sandbox"
    with _raises(CheckoutError) as e:
        read_delivery_token(cfg(env="live"), tok)
    assert e.value.code == "INVALID_TOKEN"


def test_full_lexical_with_only_multiword_skills_points_to_skills_focused(env):
    client, _, _ = env
    jd = "Requirements: design of experiments and technology transfer experience."
    sf = client.post("/api/v1/premium/preview", data={**DOCS, "job_description_text": jd})
    assert sf.status_code == 200 and "design of experiments" in sf.json()["priority_items_preview"][0]
    fl = client.post("/api/v1/premium/preview", data={**DOCS, "job_description_text": jd, "analysis_mode": "Full lexical analysis"})
    assert fl.status_code == 422 and fl.json()["error"]["code"] == "USE_SKILLS_FOCUSED"


def _bind(fn):
    def method(self):
        if "env" in inspect.signature(fn).parameters:
            with make_env() as env:
                fn(env)
        else:
            fn()
    method.__name__ = fn.__name__
    return method


for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        setattr(PremiumCheckoutTests, _name, _bind(_fn))
        del globals()[_name]  # avoid double collection under pytest

