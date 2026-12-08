#!/usr/bin/env python3
"""Owner-only admin for the $9 premium review (never exposed over HTTP).

  sandbox-e2e  Real PayPal SANDBOX run: create order -> you approve with a sandbox buyer -> capture ->
               verify -> generate the PDF through the real API routes. Writes a JSON receipt.
  revenue      Actual revenue ledger from PayPal Transaction Search (gross, fee, net) for RKS- invoices.
  refund       Refund one capture after a failed delivery or a customer request (requires --confirm).

Credentials come only from the environment (PAYPAL_CLIENT_ID / PAYPAL_CLIENT_SECRET / PAYPAL_ENV);
they are never printed or written. `refund` and `revenue` default to the sandbox.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import sys
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.services.premium_checkout import CheckoutConfig, PayPalClient  # noqa: E402


def _client(env: str) -> PayPalClient:
    if env == "live" and os.environ.get("PREMIUM_LIVE_APPROVED") != "1":
        sys.exit("live PayPal access requires PREMIUM_LIVE_APPROVED=1 (owner approval)")
    cid, sec = os.environ.get("PAYPAL_CLIENT_ID", ""), os.environ.get("PAYPAL_CLIENT_SECRET", "")
    if not (cid and sec):
        sys.exit("PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET must be set")
    return PayPalClient(CheckoutConfig(True, env, cid, sec, b"", "", "", ""))


def revenue(args) -> int:
    pp = _client(args.env)
    end = dt.datetime.now(dt.timezone.utc)
    start = end - dt.timedelta(days=min(args.days, 31))  # API window limit is 31 days per call
    r = pp._call("GET", "/v1/reporting/transactions?" + "&".join([
        f"start_date={start.strftime('%Y-%m-%dT%H:%M:%SZ')}", f"end_date={end.strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "fields=transaction_info", "page_size=500"]))
    if r.status_code != 200:
        sys.exit(f"transaction search failed: HTTP {r.status_code} (enable 'Transaction search' on the PayPal app)")
    rows = []
    for t in r.json().get("transaction_details", []):
        info = t.get("transaction_info", {})
        if not str(info.get("invoice_id", "")).startswith("RKS-"):
            continue
        gross = Decimal(info.get("transaction_amount", {}).get("value", "0"))
        fee = Decimal(info.get("fee_amount", {}).get("value", "0"))
        rows.append({"date": info.get("transaction_initiation_date"), "transaction_id": info.get("transaction_id"),
                     "event": info.get("transaction_event_code"), "status": info.get("transaction_status"),
                     "gross_usd": str(gross), "fee_usd": str(fee), "net_usd": str(gross + fee)})
    w = csv.DictWriter(sys.stdout, fieldnames=["date", "transaction_id", "event", "status", "gross_usd", "fee_usd", "net_usd"])
    w.writeheader(); w.writerows(rows)
    net = sum(Decimal(x["net_usd"]) for x in rows if x["status"] == "S")
    print(f"# env={args.env} window_days={min(args.days, 31)} settled_net_usd={net}", file=sys.stderr)
    return 0


def refund(args) -> int:
    if not args.confirm:
        sys.exit("refusing without --confirm (this returns money to the buyer)")
    pp = _client(args.env)
    if args.capture_id:  # the "Transaction ID" on the buyer's and seller's PayPal receipt
        capture_id, order_id = args.capture_id, None
    else:
        order = pp.get_order(args.order_id)
        capture_id, order_id = order["purchase_units"][0]["payments"]["captures"][0]["id"], args.order_id
    r = pp._call("POST", f"/v2/payments/captures/{capture_id}/refund",
                 body={"note_to_payer": args.reason[:255]}, request_id=f"refund-{capture_id}")
    print(json.dumps({"order_id": order_id, "capture_id": capture_id, "http": r.status_code,
                      "refund_status": (r.json() if r.content else {}).get("status")}))
    return 0 if r.status_code in (200, 201) else 1


def sandbox_e2e(args) -> int:
    from fastapi.testclient import TestClient

    from api.main import app
    from api.routes import premium as routes

    env = dict(os.environ, PAYPAL_ENV="sandbox", PREMIUM_CHECKOUT_ENABLED="1", PREMIUM_SANDBOX_ALLOWED="1",
               PREMIUM_SUPPORT_EMAIL=os.environ.get("PREMIUM_SUPPORT_EMAIL", "sandbox@example.com"),
               PREMIUM_SIGNING_SECRET=os.environ.get("PREMIUM_SIGNING_SECRET") or hashlib.sha256(os.urandom(32)).hexdigest(),
               PREMIUM_RETURN_URL=os.environ.get("PREMIUM_RETURN_URL", "https://example.com/premium-return"),
               PREMIUM_CANCEL_URL=os.environ.get("PREMIUM_CANCEL_URL", "https://example.com/"))
    cfg = CheckoutConfig.from_env(env)
    app.dependency_overrides[routes.get_config] = lambda: cfg
    c = TestClient(app)
    docs = {"resume_text": "Python MATLAB cell culture bioreactors statistical analysis",
            "job_description_text": "Python cell culture bioreactors DOE GMP statistical analysis",
            "analysis_mode": "Skills-focused analysis"}
    receipt = {"env": "sandbox", "started": dt.datetime.now(dt.timezone.utc).isoformat(), "steps": {}}
    pv = c.post("/api/v1/premium/preview", data=docs); receipt["steps"]["preview"] = pv.status_code
    digest = pv.json()["analysis_digest"]
    od = c.post("/api/v1/premium/order", data={"analysis_digest": digest}); receipt["steps"]["order"] = od.status_code
    print("Approve with a SANDBOX buyer account, then press Enter:\n", od.json()["approve_url"])
    input()
    cp = c.post("/api/v1/premium/capture", data={"order_id": od.json()["order_id"], "analysis_digest": digest})
    receipt["steps"]["capture"] = cp.status_code
    rep = c.post("/api/v1/premium/report", data={**docs, "delivery_token": cp.json().get("delivery_token", "")})
    receipt["steps"]["report"] = rep.status_code
    receipt["pdf_sha256"] = hashlib.sha256(rep.content).hexdigest() if rep.status_code == 200 else None
    dup = c.post("/api/v1/premium/order", data={"analysis_digest": digest}); receipt["steps"]["duplicate_order"] = dup.status_code
    receipt["order_id"] = od.json()["order_id"]
    receipt["passed"] = (pv.status_code, od.status_code, cp.status_code, rep.status_code) == (200, 200, 200, 200)
    # 409 only if the PayPal account blocks duplicate invoice IDs (Account Settings -> Payment preferences).
    receipt["duplicate_invoice_blocking_verified"] = dup.status_code == 409
    with open(args.out, "w") as fh:
        json.dump(receipt, fh, indent=1)
    print(json.dumps(receipt, indent=1))
    return 0 if receipt["passed"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("revenue"); a.add_argument("--env", default="sandbox", choices=["sandbox", "live"]); a.add_argument("--days", type=int, default=31); a.set_defaults(f=revenue)
    b = sub.add_parser("refund"); g = b.add_mutually_exclusive_group(required=True); g.add_argument("--order-id"); g.add_argument("--capture-id", help="PayPal Transaction ID from the receipt"); b.add_argument("--reason", required=True); b.add_argument("--env", default="sandbox", choices=["sandbox", "live"]); b.add_argument("--confirm", action="store_true"); b.set_defaults(f=refund)
    s = sub.add_parser("sandbox-e2e"); s.add_argument("--out", default="premium_sandbox_e2e_receipt.json"); s.set_defaults(f=sandbox_e2e)
    args = ap.parse_args()
    return args.f(args)


if __name__ == "__main__":
    raise SystemExit(main())
