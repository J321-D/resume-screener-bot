"""Automated $9 premium review checkout: PayPal Orders v2, server-verified, stateless.

Flow (no résumé text is ever stored server-side):
  1. preview  : client sends documents -> server returns a short premium preview and an
                analysis digest = HMAC(server secret, mode + SHA-256 of each document text).
  2. order    : client sends the digest -> server creates a PayPal order for exactly $9.00 USD
                with custom_id = digest and invoice_id = "RKS-" + digest. PayPal rejects a second
                order with the same invoice_id, which prevents paying twice for the same documents.
  3. approve  : buyer approves on paypal.com and returns to /premium-return?token=<order id>.
  4. capture  : server captures the order and verifies status, amount, currency and custom_id,
                then returns a signed delivery token bound to (order id, digest, expiry).
  5. report   : client re-sends the same documents (kept only in the browser tab) with the token.
                Server re-derives the digest, checks it equals the token's, re-checks with PayPal
                that the capture is still COMPLETED (refunded/reversed payments are refused), and
                streams the PDF. Re-downloads are idempotent until the token expires.

Checkout is OFF unless PREMIUM_CHECKOUT_ENABLED=1. Live PayPal additionally requires
PREMIUM_LIVE_APPROVED=1; otherwise only the PayPal sandbox can be used.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from decimal import Decimal

import httpx

PRICE = Decimal("9.00")
CURRENCY = "USD"
PRODUCT_NAME = "Premium Tailored Resume Review"
TOKEN_TTL_SECONDS = 7 * 24 * 3600
PAYPAL_BASES = {"sandbox": "https://api-m.sandbox.paypal.com", "live": "https://api-m.paypal.com"}
REFUSED_CAPTURE_STATES = {"REFUNDED", "PARTIALLY_REFUNDED", "REVERSED", "DECLINED", "FAILED"}


class CheckoutError(Exception):
    """Public, safe-to-display error with an HTTP status."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


@dataclass(frozen=True)
class CheckoutConfig:
    enabled: bool
    env: str
    client_id: str
    client_secret: str
    signing_secret: bytes
    return_url: str
    cancel_url: str

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "CheckoutConfig":
        e = os.environ if environ is None else environ
        env = e.get("PAYPAL_ENV", "sandbox")
        enabled = e.get("PREMIUM_CHECKOUT_ENABLED") == "1"
        if env not in PAYPAL_BASES:
            raise RuntimeError("PAYPAL_ENV must be 'sandbox' or 'live'")
        if env == "live" and e.get("PREMIUM_LIVE_APPROVED") != "1":
            enabled = False  # live money requires an explicit owner approval flag
        secret = e.get("PREMIUM_SIGNING_SECRET", "")
        if enabled and len(secret) < 32:
            raise RuntimeError("PREMIUM_SIGNING_SECRET must be at least 32 characters when checkout is enabled")
        return cls(enabled, env, e.get("PAYPAL_CLIENT_ID", ""), e.get("PAYPAL_CLIENT_SECRET", ""),
                   secret.encode(), e.get("PREMIUM_RETURN_URL", ""), e.get("PREMIUM_CANCEL_URL", ""))


def analysis_digest(cfg: CheckoutConfig, mode: str, resume_texts: list[str], jd_text: str) -> str:
    parts = [mode, *[hashlib.sha256(t.encode()).hexdigest() for t in resume_texts],
             "JD", hashlib.sha256(jd_text.encode()).hexdigest()]
    return hmac.new(cfg.signing_secret, "|".join(parts).encode(), hashlib.sha256).hexdigest()[:32]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_delivery_token(cfg: CheckoutConfig, order_id: str, digest: str, now: float | None = None) -> str:
    body = _b64(json.dumps({"o": order_id, "d": digest, "x": int((now or time.time()) + TOKEN_TTL_SECONDS)},
                           separators=(",", ":")).encode())
    sig = _b64(hmac.new(cfg.signing_secret, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_delivery_token(cfg: CheckoutConfig, token: str, now: float | None = None) -> dict:
    try:
        body, sig = token.split(".", 1)
        expected = _b64(hmac.new(cfg.signing_secret, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            raise ValueError
        claims = json.loads(_unb64(body))
    except Exception:
        raise CheckoutError(403, "INVALID_TOKEN", "This download link is not valid.") from None
    if claims.get("x", 0) < (now or time.time()):
        raise CheckoutError(410, "TOKEN_EXPIRED", "This download link has expired. Contact support with your PayPal receipt.")
    return claims


def verify_paid_order(order: dict, digest: str) -> str:
    """Return the capture id if the order is a completed $9.00 USD payment for this digest."""
    if order.get("status") != "COMPLETED":
        raise CheckoutError(402, "NOT_PAID", "Payment is not complete.")
    units = order.get("purchase_units") or []
    if len(units) != 1:
        raise CheckoutError(403, "WRONG_ANALYSIS", "This payment belongs to different documents.")
    captures = ((units[0].get("payments") or {}).get("captures")) or []
    if len(captures) != 1:
        raise CheckoutError(402, "NOT_PAID", "Payment is not complete.")
    cap = captures[0]
    # GET order puts custom_id on the purchase unit; the capture response puts it on the capture.
    ids = {x for x in (units[0].get("custom_id"), cap.get("custom_id")) if x is not None}
    if ids != {digest}:
        raise CheckoutError(403, "WRONG_ANALYSIS", "This payment belongs to different documents.")
    if cap.get("status") in REFUSED_CAPTURE_STATES:
        raise CheckoutError(402, "PAYMENT_REVERSED", "This payment was refunded or reversed.")
    if cap.get("status") != "COMPLETED":
        raise CheckoutError(402, "NOT_PAID", "Payment is still pending at PayPal. Try again shortly.")
    amount = cap.get("amount") or {}
    if amount.get("currency_code") != CURRENCY or Decimal(str(amount.get("value", "0"))) != PRICE:
        raise CheckoutError(402, "WRONG_AMOUNT", "Payment amount does not match the price.")
    return str(cap.get("id"))


def _issue(r: httpx.Response) -> str | None:
    try:
        return (r.json().get("details") or [{}])[0].get("issue")
    except Exception:
        return None


class PayPalClient:
    """Minimal PayPal REST client (OAuth client-credentials, Orders v2). Injected transport for tests."""

    def __init__(self, cfg: CheckoutConfig, http: httpx.Client | None = None):
        self.cfg, self.base = cfg, PAYPAL_BASES[cfg.env]
        self.http = http or httpx.Client(timeout=20)

    def _token(self) -> str:
        r = self.http.post(f"{self.base}/v1/oauth2/token", data={"grant_type": "client_credentials"},
                           auth=(self.cfg.client_id, self.cfg.client_secret))
        if r.status_code != 200:
            raise CheckoutError(503, "PAYMENTS_UNAVAILABLE", "Payments are temporarily unavailable.")
        return r.json()["access_token"]

    def _call(self, method: str, path: str, *, body: dict | None = None, request_id: str | None = None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        if request_id:
            headers["PayPal-Request-Id"] = request_id  # PayPal-side idempotency for retries
        return self.http.request(method, f"{self.base}{path}", json=body, headers=headers)

    def create_order(self, digest: str) -> dict:
        body = {"intent": "CAPTURE", "purchase_units": [{
            "custom_id": digest, "invoice_id": f"RKS-{digest}", "description": PRODUCT_NAME,
            "amount": {"currency_code": CURRENCY, "value": str(PRICE)}}],
            "payment_source": {"paypal": {"experience_context": {
                "brand_name": "Resume Keyword Screener", "shipping_preference": "NO_SHIPPING",
                "user_action": "PAY_NOW", "return_url": self.cfg.return_url, "cancel_url": self.cfg.cancel_url}}}}
        r = self._call("POST", "/v2/checkout/orders", body=body, request_id=f"create-{digest}")
        if r.status_code not in (200, 201):
            if _issue(r) == "DUPLICATE_INVOICE_ID":
                raise CheckoutError(409, "ALREADY_PURCHASED", "These documents were already purchased. Use your original download link or contact support with your PayPal receipt.")
            raise CheckoutError(502, "ORDER_FAILED", "Could not start checkout. You have not been charged.")
        order = r.json()
        approve = next((l["href"] for l in order.get("links", []) if l.get("rel") in ("payer-action", "approve")), None)
        if not approve:
            raise CheckoutError(502, "ORDER_FAILED", "Could not start checkout. You have not been charged.")
        return {"order_id": order["id"], "approve_url": approve}

    def get_order(self, order_id: str) -> dict:
        r = self._call("GET", f"/v2/checkout/orders/{order_id}")
        if r.status_code == 404:
            raise CheckoutError(404, "ORDER_NOT_FOUND", "Payment not found.")
        if r.status_code != 200:
            raise CheckoutError(503, "PAYMENTS_UNAVAILABLE", "Payments are temporarily unavailable.")
        return r.json()

    def capture(self, order_id: str) -> dict:
        r = self._call("POST", f"/v2/checkout/orders/{order_id}/capture", body={}, request_id=f"capture-{order_id}")
        if r.status_code in (200, 201):
            return r.json()
        issue = _issue(r)
        if issue == "ORDER_ALREADY_CAPTURED":
            return self.get_order(order_id)  # idempotent: a retried capture returns the existing result
        if issue == "DUPLICATE_INVOICE_ID":
            raise CheckoutError(409, "ALREADY_PURCHASED", "These documents were already purchased. Use your original download link or contact support with your PayPal receipt.")
        raise CheckoutError(402, "CAPTURE_FAILED", "PayPal did not complete the payment. You have not been charged.")
