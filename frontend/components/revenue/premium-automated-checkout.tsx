"use client";

import { useEffect, useRef, useState } from "react";

import { premiumCapture, premiumCreateOrder, premiumPreview, premiumRecover, premiumReport, type PremiumPreview } from "@/lib/api";
import type { AnalysisInputs, PublicError } from "@/lib/contracts";

type Stage = "idle" | "previewing" | "ready" | "unavailable" | "paying" | "awaiting" | "capturing" | "delivering" | "done" | "error";

/** Preview answers that a retry cannot change: show the reason, no retry button and no price. */
const NOT_FOR_SALE = new Set(["NOT_USEFUL_FOR_THIS_JOB", "USE_SKILLS_FOCUSED"]);

interface Props {
  inputs: AnalysisInputs;
  stale: boolean;
}

const UNKNOWN_FAILURE =
  "Something went wrong and the payment status could not be confirmed. If you approved a payment, do not pay again: use “I approved it, get my report” or “Already paid?” with your recovery code.";

function messageOf(error: unknown): string {
  const e = error as Partial<PublicError> | undefined;
  return e?.message && e.code !== "network_error" && e.code !== "request_timeout" ? e.message : UNKNOWN_FAILURE;
}

/**
 * Automated $9 premium review. Documents stay in this tab's memory only: PayPal approval opens in a
 * new tab, and this tab captures the payment and downloads the report. Nothing is written to
 * browser storage, and no document text is sent to PayPal.
 */
export function PremiumAutomatedCheckout({ inputs, stale }: Props) {
  const [stage, setStage] = useState<Stage>("idle");
  const [preview, setPreview] = useState<PremiumPreview | null>(null);
  const [orderId, setOrderId] = useState<string | null>(null);
  const [approveUrl, setApproveUrl] = useState<string | null>(null);
  const [delivered, setDelivered] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [recovery, setRecovery] = useState("");
  const token = useRef<string | null>(null);
  const inFlight = useRef(false);

  function loadPreview() {
    setError(null);
    setStage("previewing");
    premiumPreview(inputs)
      .then((p) => { setPreview(p); setStage("ready"); })
      .catch((e) => {
        setError(messageOf(e));
        setStage(NOT_FOR_SALE.has((e as Partial<PublicError>)?.code ?? "") ? "unavailable" : "error");
      });
  }

  useEffect(() => {
    if (stale || stage !== "idle") return;
    loadPreview();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inputs, stale, stage]);

  useEffect(() => {
    if (stage !== "awaiting" || typeof BroadcastChannel === "undefined") return;
    const channel = new BroadcastChannel("rks-premium");
    channel.onmessage = (event: MessageEvent<{ orderId?: string }>) => {
      if (event.data?.orderId && event.data.orderId === orderId) void complete();
    };
    return () => channel.close();
  });

  async function pay() {
    if (!preview) return;
    setError(null);
    // Open the tab synchronously inside the click so popup blockers allow it; navigate it once the order exists.
    const tab = window.open("about:blank", "_blank");
    setStage("paying");
    try {
      const order = await premiumCreateOrder(preview.analysis_digest);
      setOrderId(order.order_id);
      setApproveUrl(order.approve_url);
      if (tab) {
        tab.opener = null;
        tab.location.href = order.approve_url;
      }
      setStage("awaiting");
    } catch (e) {
      tab?.close();
      setError(messageOf(e));
      setStage("ready");
    }
  }

  async function complete(id: string | null = orderId, recovering = false) {
    // With a delivery token in hand (e.g. after a no-preview recovery) a re-download needs no preview.
    if (!id || inFlight.current || (!preview && !recovering && !token.current)) return;
    const before = stage;
    inFlight.current = true;
    setError(null);
    try {
      if (!token.current) {
        setStage("capturing");
        // Recovery works from the documents alone, so it never depends on a successful preview.
        token.current = (recovering || !preview
          ? await premiumRecover(inputs, id)
          : await premiumCapture(id, preview.analysis_digest)).delivery_token;
      }
      setStage("delivering");
      let blob: Blob;
      try {
        blob = await premiumReport(inputs, token.current);
      } catch (e) {
        if ((e as Partial<PublicError>)?.code !== "TOKEN_EXPIRED") throw e;
        token.current = (await premiumRecover(inputs, id)).delivery_token;  // expired link: fetch a fresh one once
        blob = await premiumReport(inputs, token.current);
      }
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "premium-tailored-resume-review.pdf";
      a.click();
      URL.revokeObjectURL(url);
      setDelivered(true);
      setStage("done");
    } catch (e) {
      setError(messageOf(e));
      setStage(token.current ? "done" : recovering ? before : id ? "awaiting" : "ready");
    } finally {
      inFlight.current = false;
    }
  }

  if (stale) return null;
  const support = preview?.support_email;
  const recoveryForm = (
    <details>
      <summary>Already paid?</summary>
      <p className="small">Use the same résumé, job description and analysis mode you paid for.</p>
      <label htmlFor="premium-recovery">Recovery code (PayPal order ID) from the PayPal return page</label>
      <input id="premium-recovery" value={recovery} onChange={(e) => setRecovery(e.target.value.trim().toUpperCase())} />
      <button className="button button-quiet" type="button" disabled={!/^[A-Z0-9]{8,64}$/.test(recovery)}
        onClick={() => { token.current = null; setOrderId(recovery); void complete(recovery, true); }}>Get my report</button>
    </details>
  );
  return (
    <section className="premium-checkout panel" aria-labelledby="premium-auto-title">
      {stage !== "unavailable" && (
        <p className="eyebrow">Optional · ${preview?.price_usd ?? "9.00"} one time{preview?.sandbox ? " · SANDBOX TEST MODE" : ""}</p>
      )}
      <h2 id="premium-auto-title">Premium Tailored Resume Review</h2>
      {stage === "previewing" && <p>Preparing your preview…</p>}
      {stage === "error" && !preview && (
        <>
          <button className="button button-quiet" type="button" onClick={loadPreview}>Retry preview</button>
          {recoveryForm}
        </>
      )}
      {stage === "unavailable" && recoveryForm}
      {preview && (
        <>
          <p>
            {preview.priority_items_total} prioritized review items and {preview.strength_items_total} evidence-backed
            strengths for this résumé, job description and analysis mode, as a downloadable PDF. It measures keyword
            overlap; it does not predict interviews or applicant-tracking-system outcomes.
          </p>
          {preview.priority_items_preview.length > 0 && (
            <ul aria-label="Preview of the first review items">
              {preview.priority_items_preview.map((item) => <li key={item}>{item}</li>)}
            </ul>
          )}
        </>
      )}
      {stage === "ready" && (
        <>
          <button className="button button-primary" type="button" onClick={() => void pay()}>Pay $9 with PayPal</button>
          {recoveryForm}

        </>
      )}
      {stage === "paying" && <p>Opening PayPal…</p>}
      {stage === "awaiting" && (
        <>
          <p>Approve the payment in the PayPal tab, then come back here. Keep this tab open: your documents exist only in this tab.</p>
          {approveUrl && <p className="small">PayPal tab didn&apos;t open? <a href={approveUrl} target="_blank" rel="noopener noreferrer">Open PayPal</a>.</p>}
          <button className="button button-primary" type="button" onClick={() => void complete()}>I approved it, get my report</button>
          {orderId && <p className="small">Recovery code: <code>{orderId}</code></p>}
        </>
      )}
      {(stage === "capturing" || stage === "delivering") && <p role="status">{stage === "capturing" ? "Confirming payment with PayPal…" : "Generating your report…"}</p>}
      {stage === "done" && (
        <button className="button button-quiet" type="button" onClick={() => void complete()}>
          {delivered ? "Download the report again" : "Try generating the report again"}
        </button>
      )}
      {error && <p role="alert">{error}</p>}
      <p className="small">
        Payment is processed by PayPal; card details never reach this site. Your résumé text is never sent to PayPal
        and is not stored by this site. If the report cannot be generated after payment, use the retry button
        {support ? <> or email <a href={`mailto:${support}`}>{support}</a> with your recovery code</> : null}; failed
        deliveries are refunded. <a href="/premium-terms">Price, delivery, refund and privacy terms</a>.
      </p>
    </section>
  );
}
