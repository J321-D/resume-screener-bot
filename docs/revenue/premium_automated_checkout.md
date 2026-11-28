# Automated $9 premium review: architecture, activation and owner checklist

Status: **built and tested against a fake PayPal; DISABLED.** Not activated until the real PayPal
sandbox end-to-end run passes, an independent exact-head review approves it, the hosting decision below is
made, and Jeffrey approves live mode.

## Flow (stateless; no résumé storage, no payment database)
1. Free analysis (unchanged).
2. `POST /api/v1/premium/preview`: prioritized-item counts plus the first 2 items, and an **analysis digest**
   = HMAC(`PREMIUM_SIGNING_SECRET`, mode + SHA-256 of each document). It identifies the documents without revealing them.
3. `POST /api/v1/premium/order`: PayPal Orders v2, exactly $9.00 USD, `custom_id`=digest,
   `invoice_id`=`RKS-<digest>`. PayPal rejects a second paid order for the same invoice id (**duplicate-payment
   prevention**). `PayPal-Request-Id` makes retries idempotent.
4. The buyer approves in a new tab. The original tab keeps the documents in memory only, with no browser storage.
5. `POST /api/v1/premium/capture`: server-side capture and **verification** (status COMPLETED, one capture,
   9.00 USD, custom_id == digest). A retried capture returns the existing result. It returns an HMAC-signed
   delivery token (order id, digest, 7-day expiry).
6. `POST /api/v1/premium/report`: verifies the token, recomputes the digest from the re-sent documents, re-checks
   the order with PayPal (**refunded/reversed payments are refused**), then streams the PDF (`no-store`). Re-download is idempotent.
7. **Recovery:** the return page shows the PayPal order id as a recovery code. With the same documents, entering it
   captures (if needed) or re-verifies, then delivers. The buyer is never charged twice.

## Failure handling
| Failure | Result |
| --- | --- |
| Buyer abandons PayPal | Order never captured, no charge |
| Capture fails / not approved | 402, no charge; buyer can retry |
| Report generation fails after payment | Retry button (token stays valid); else refund via `scripts/premium_admin.py refund` |
| Tab closed after paying | Recovery code flow |
| Refund / reversal | Report endpoint refuses that payment from then on |
| Documents changed after payment | 403: payment unlocks only the documents it was bought for |

## Revenue accounting (actual cash only)
`scripts/premium_admin.py revenue --env live` lists `RKS-` transactions from PayPal Transaction Search with gross, fee and net,
plus settled net. PayPal is the system of record. Record verified rows in the Project Jeffrey revenue registry only from this output.

## PayPal vs Stripe (decision: PayPal, behind a small client that could be swapped)
| | PayPal Orders v2 | Stripe Checkout |
| --- | --- | --- |
| Existing setup | Already used by the earlier Payment Link path | None found |
| Per-sale fee on $9 | US rate **not verified this session** (fee page blocked); confirm at paypal.com/merchantfees before live | 2.9% + 30¢ = **$0.56** ([stripe.com/pricing](https://stripe.com/pricing)) |
| Refunds | Processing fee policy to confirm | No refund fee; original fee not returned |
| Monthly fees | None for standard checkout (confirm) | None |
| Integration here | Done (this PR) | Would need a new account + webhook or session-retrieve logic |
Recommendation: launch on PayPal (no new account). Re-evaluate Stripe if fees on $9 exceed ~$0.60 or buyers abandon at PayPal.

## Hosting (blocks taking money)
* **Vercel Hobby**: Vercel Terms §4: "You shall only use the Services under a Hobby plan for your personal or non-commercial use."
  The frontend must not take payments on Hobby. $0 options to verify: Netlify free or Cloudflare Pages (third-party
  summary, checked 2026-09-16, says neither restricts free plans to personal use), or Vercel Pro ($20/mo, violates the $0 cap).
* **Render free** (API): docs say "Do not use them for production applications"; it spins down after 15 min idle
  (about 1 min cold start) and has 750 free hours a month. Acceptable for a sandbox; a production choice for the owner.

## Environment
API: `PREMIUM_CHECKOUT_ENABLED=1`, `PAYPAL_ENV=sandbox|live`, `PREMIUM_LIVE_APPROVED=1` (live only),
`PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET`, `PREMIUM_SIGNING_SECRET` (>=32 chars), `PREMIUM_RETURN_URL`
(`https://<frontend>/premium-return`), `PREMIUM_CANCEL_URL`.
Frontend: `NEXT_PUBLIC_PREMIUM_AUTOMATED_CHECKOUT=1`.

## Owner steps (in order)
1. Create a PayPal **sandbox** REST app (developer.paypal.com, free) and run
   `PAYPAL_CLIENT_ID=… PAYPAL_CLIENT_SECRET=… python3 scripts/premium_admin.py sandbox-e2e` and approve with a sandbox buyer.
   The JSON receipt must show `"passed": true` (200/200/200/200 and 409 on a duplicate order).
2. Choose compliant hosting (above).
3. Independent exact-head review of this PR.
4. Approve live: set live credentials, `PAYPAL_ENV=live`, `PREMIUM_LIVE_APPROVED=1`, then turn on both flags. Rollback: unset either flag (every endpoint returns 404).
