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
    support_email: str = ""

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "CheckoutConfig":
        e = os.environ if environ is None else environ
        enabled = e.get("PREMIUM_CHECKOUT_ENABLED") == "1"
        env = e.get("PAYPAL_ENV", "sandbox")
        if not enabled:
            return cls(False, env if env in PAYPAL_BASES else "sandbox", "", "", b"", "", "", "")
        if env not in PAYPAL_BASES:
            raise RuntimeError("PAYPAL_ENV must be 'sandbox' or 'live'")
        if env == "live" and e.get("PREMIUM_LIVE_APPROVED") != "1":
            enabled = False  # live money requires an explicit owner approval flag
        if env == "sandbox" and e.get("PREMIUM_SANDBOX_ALLOWED") != "1":
            enabled = False  # sandbox buyers pay with fake money: never on a public production deployment
        if not enabled:
            return cls(False, env, "", "", b"", "", "", "")
        secret = e.get("PREMIUM_SIGNING_SECRET", "")
        required = {"PAYPAL_CLIENT_ID": e.get("PAYPAL_CLIENT_ID", ""), "PAYPAL_CLIENT_SECRET": e.get("PAYPAL_CLIENT_SECRET", ""),
                    "PREMIUM_RETURN_URL": e.get("PREMIUM_RETURN_URL", ""), "PREMIUM_CANCEL_URL": e.get("PREMIUM_CANCEL_URL", ""),
                    "PREMIUM_SUPPORT_EMAIL": e.get("PREMIUM_SUPPORT_EMAIL", "")}
        missing = [k for k, v in required.items() if not v]
        if missing:
            raise RuntimeError(f"checkout enabled but missing: {', '.join(missing)}")
        if len(secret) < 32:
            raise RuntimeError("PREMIUM_SIGNING_SECRET must be at least 32 characters when checkout is enabled")
        return cls(True, env, required["PAYPAL_CLIENT_ID"], required["PAYPAL_CLIENT_SECRET"], secret.encode(),
                   required["PREMIUM_RETURN_URL"], required["PREMIUM_CANCEL_URL"], required["PREMIUM_SUPPORT_EMAIL"])


def analysis_digest(cfg: CheckoutConfig, mode: str, resume_texts: list[str], jd_text: str) -> str:
    parts = [mode, *[hashlib.sha256(t.encode()).hexdigest() for t in resume_texts],
             "JD", hashlib.sha256(jd_text.encode()).hexdigest()]
    return hmac.new(cfg.signing_secret, ("digest-v1|" + "|".join(parts)).encode(), hashlib.sha256).hexdigest()[:32]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def issue_delivery_token(cfg: CheckoutConfig, order_id: str, digest: str, now: float | None = None) -> str:
    # "e" binds the token to the PayPal environment: a sandbox token is refused by a live deployment and vice versa.
    body = _b64(json.dumps({"o": order_id, "d": digest, "e": cfg.env, "x": int((now or time.time()) + TOKEN_TTL_SECONDS)},
                           separators=(",", ":")).encode())
    sig = _b64(hmac.new(cfg.signing_secret, ("token-v1|" + body).encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_delivery_token(cfg: CheckoutConfig, token: str, now: float | None = None) -> dict:
    try:
        body, sig = token.split(".", 1)
        expected = _b64(hmac.new(cfg.signing_secret, ("token-v1|" + body).encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            raise ValueError
        claims = json.loads(_unb64(body))
        if claims.get("e") != cfg.env:
            raise ValueError
    except Exception:
        raise CheckoutError(403, "INVALID_TOKEN", "This download link is not valid.") from None
    if claims.get("x", 0) < (now or time.time()):
        raise CheckoutError(410, "TOKEN_EXPIRED", "This download link has expired. Use \"Already paid?\" with your recovery code to get a new one.")
    return claims


def order_matches_digest(order: dict, digest: str) -> bool:
    """True if the order's single purchase unit carries this analysis digest as custom_id (checked before capture)."""
    units = order.get("purchase_units") or []
    if len(units) != 1:
        return False
    cid = units[0].get("custom_id")
    return isinstance(cid, str) and hmac.compare_digest(cid, digest)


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
        raise CheckoutError(402, "NOT_PAID", "Payment is still pending at PayPal. Do not pay again; try again in a few minutes.")
    amount = cap.get("amount") or {}
    if amount.get("currency_code") != CURRENCY or Decimal(str(amount.get("value", "0"))) != PRICE:
        raise CheckoutError(402, "WRONG_AMOUNT", "Payment amount does not match the price.")
    return str(cap.get("id"))


def _issue(r: httpx.Response) -> str | None:  # noqa: D401
    try:
        return (r.json().get("details") or [{}])[0].get("issue")
    except Exception:
        return None


STATUS_UNKNOWN = ("PayPal did not answer in time, so the payment status is unknown. Do not pay again: "
                  "use \"I approved it, get my report\" or \"Already paid?\" with your recovery code in a minute.")


PRE_CHARGE_DECLINES = {"INSTRUMENT_DECLINED", "PAYER_CANNOT_PAY", "TRANSACTION_REFUSED", "PAYER_ACTION_REQUIRED",
                       "ORDER_NOT_APPROVED", "COMPLIANCE_VIOLATION"}


def _has_completed_capture(order: dict) -> bool:
    units = order.get("purchase_units") or []
    caps = ((units[0].get("payments") or {}).get("captures") or []) if units else []
    return any(c.get("status") == "COMPLETED" for c in caps)


class PayPalClient:
    """Minimal PayPal REST client (OAuth client-credentials, Orders v2). Injected transport for tests."""

    def __init__(self, cfg: CheckoutConfig, http: httpx.Client | None = None):
        self.cfg, self.base = cfg, PAYPAL_BASES[cfg.env]
        self.http = http or httpx.Client(timeout=20)
        self._access: tuple[str, float] | None = None

    def _token(self) -> str:
        if self._access and self._access[1] > time.time() + 60:
            return self._access[0]
        r = self._send("POST", "/v1/oauth2/token", data={"grant_type": "client_credentials"},
                       auth=(self.cfg.client_id, self.cfg.client_secret))
        if r.status_code != 200:
            # Used on every path (including after payment), so never claim "not charged" here.
            raise CheckoutError(503, "PAYMENT_STATUS_UNKNOWN", STATUS_UNKNOWN)
        body = r.json()
        self._access = (body["access_token"], time.time() + float(body.get("expires_in", 300)))
        return self._access[0]

    def _send(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return self.http.request(method, f"{self.base}{path}", **kw)
        except httpx.HTTPError:
            raise CheckoutError(503, "PAYMENT_STATUS_UNKNOWN", STATUS_UNKNOWN) from None

    def _call(self, method: str, path: str, *, body: dict | None = None, request_id: str | None = None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        if request_id:
            headers["PayPal-Request-Id"] = request_id  # PayPal-side idempotency for retries
        return self._send(method, path, json=body, headers=headers)

    def create_order(self, digest: str) -> dict:
        body = {"intent": "CAPTURE", "purchase_units": [{
            "custom_id": digest, "invoice_id": f"RKS-{digest}", "description": PRODUCT_NAME,
            "amount": {"currency_code": CURRENCY, "value": str(PRICE)}}],
            "payment_source": {"paypal": {"experience_context": {
                "brand_name": "Resume Keyword Screener", "shipping_preference": "NO_SHIPPING",
                "user_action": "PAY_NOW", "return_url": self.cfg.return_url, "cancel_url": self.cfg.cancel_url}}}}
        # No PayPal-Request-Id here: replaying it would return an already-completed order without an approval link.
        try:
            r = self._call("POST", "/v2/checkout/orders", body=body)
        except CheckoutError as e:
            if e.code == "PAYMENT_STATUS_UNKNOWN":  # nothing can have been charged before approval
                raise CheckoutError(503, "PAYMENTS_UNAVAILABLE", "Could not reach PayPal. You have not been charged.") from None
            raise
        if r.status_code not in (200, 201):
            if _issue(r) == "DUPLICATE_INVOICE_ID":
                raise CheckoutError(409, "ALREADY_PURCHASED", "These documents were already purchased. Use \"Already paid?\" with your recovery code.")
            raise CheckoutError(502, "ORDER_FAILED", "Could not start checkout. You have not been charged.")
        order = r.json()
        approve = next((l["href"] for l in order.get("links", []) if l.get("rel") in ("payer-action", "approve")), None)
        if not approve:
            raise CheckoutError(502, "ORDER_FAILED", "Could not start checkout. You have not been charged.")
        return {"order_id": order["id"], "approve_url": approve}

    def get_order(self, order_id: str) -> dict:
        r = self._call("GET", f"/v2/checkout/orders/{order_id}")
        if r.status_code == 404:
            raise CheckoutError(404, "ORDER_NOT_FOUND", "Payment not found. Check the recovery code.")
        if r.status_code != 200:
            raise CheckoutError(503, "PAYMENT_STATUS_UNKNOWN", STATUS_UNKNOWN)
        return r.json()

    def capture_and_fetch(self, order_id: str) -> dict:
        """Capture (idempotent), then ALWAYS return the full GET order, whose shape carries custom_id.

        The capture response may be minimal and omit custom_id, so verification never relies on it.
        """
        r = self._call("POST", f"/v2/checkout/orders/{order_id}/capture", body={}, request_id=f"capture-{order_id}")
        if r.status_code not in (200, 201):
            issue = _issue(r)
            if issue == "DUPLICATE_INVOICE_ID":
                raise CheckoutError(409, "ALREADY_PURCHASED", "These documents were already purchased. Use \"Already paid?\" with your earlier recovery code; this second order was not charged.")
            # Never infer "not charged" from a capture error: read the authoritative order first.
            order = self.get_order(order_id)
            if _has_completed_capture(order):
                return order
            if issue in ("ORDER_NOT_APPROVED", "PAYER_ACTION_REQUIRED"):
                raise CheckoutError(402, "NOT_APPROVED", "PayPal has not received your approval yet. Finish in the PayPal tab, then try again. No completed payment was found.")
            if r.status_code < 500 and issue in PRE_CHARGE_DECLINES:
                raise CheckoutError(402, "CAPTURE_FAILED", "PayPal declined the payment. No completed payment was found, so you have not been charged.")
            return order  # verify_paid_order reports the exact state (pending/not paid) without guessing
        return self.get_order(order_id)
