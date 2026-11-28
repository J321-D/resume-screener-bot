"use client";

import { useEffect, useRef, useState } from "react";

import { premiumCapture, premiumCreateOrder, premiumPreview, premiumReport, type PremiumPreview } from "@/lib/api";
import type { AnalysisInputs, PublicError } from "@/lib/contracts";

type Stage = "idle" | "previewing" | "ready" | "paying" | "awaiting" | "capturing" | "delivering" | "done" | "error";

interface Props {
  inputs: AnalysisInputs;
  stale: boolean;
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
  const [error, setError] = useState<string | null>(null);
  const token = useRef<string | null>(null);
  const [recovery, setRecovery] = useState("");

  useEffect(() => {
    if (stale || stage !== "idle") return;
    setStage("previewing");
    premiumPreview(inputs)
      .then((p) => { setPreview(p); setStage("ready"); })
      .catch((e: PublicError) => { setError(e.message); setStage("error"); });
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
    setStage("paying");
    try {
      const order = await premiumCreateOrder(preview.analysis_digest);
      setOrderId(order.order_id);
      window.open(order.approve_url, "_blank", "noopener");
      setStage("awaiting");
    } catch (e) {
      setError((e as PublicError).message);
      setStage("ready");
    }
  }

  async function complete(id: string | null = orderId) {
    if (!preview || !id) return;
    setError(null);
    try {
      if (!token.current) {
        setStage("capturing");
        token.current = (await premiumCapture(id, preview.analysis_digest)).delivery_token;
      }
      setStage("delivering");
      const blob = await premiumReport(inputs, token.current);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "premium-tailored-resume-review.pdf";
      a.click();
      URL.revokeObjectURL(url);
      setStage("done");
    } catch (e) {
      setError((e as PublicError).message);
      setStage(token.current ? "done" : orderId ? "awaiting" : "ready");
    }
  }

  if (stale) return null;
  return (
    <section className="premium-checkout panel" aria-labelledby="premium-auto-title">
      <p className="eyebrow">Optional · ${preview?.price_usd ?? "9.00"} one time{preview?.sandbox ? " · SANDBOX TEST MODE" : ""}</p>
      <h2 id="premium-auto-title">Premium Tailored Resume Review</h2>
      {stage === "previewing" && <p>Preparing your preview…</p>}
      {preview && (
        <>
          <p>
            {preview.priority_items_total} prioritized review items and {preview.strength_items_total} evidence-backed
            strengths, as a downloadable PDF. It measures keyword overlap with this job description; it does not
            predict interviews or applicant-tracking-system outcomes.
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
          <details>
            <summary>Already paid?</summary>
            <label htmlFor="premium-recovery">Recovery code from the PayPal return page</label>
            <input id="premium-recovery" value={recovery} onChange={(e) => setRecovery(e.target.value.trim().toUpperCase())} />
            <button className="button button-quiet" type="button" disabled={!/^[A-Z0-9]{8,64}$/.test(recovery)}
              onClick={() => { setOrderId(recovery); void complete(recovery); }}>Get my report</button>
          </details>
        </>
      )}
      {stage === "paying" && <p>Opening PayPal…</p>}
      {stage === "awaiting" && (
        <>
          <p>Approve the payment in the PayPal tab, then come back here. Keep this tab open: your documents exist only in this tab.</p>
          <button className="button button-primary" type="button" onClick={() => void complete()}>I approved it, get my report</button>
          {orderId && <p className="small">Recovery code: <code>{orderId}</code></p>}
        </>
      )}
      {(stage === "capturing" || stage === "delivering") && <p>{stage === "capturing" ? "Confirming payment with PayPal…" : "Generating your report…"}</p>}
      {stage === "done" && (
        <button className="button button-quiet" type="button" onClick={() => void complete()}>Download the report again</button>
      )}
      {error && <p role="alert">{error}</p>}
      <p className="small">
        Payment is processed by PayPal; card details never reach this site. Your résumé text is never sent to PayPal
        and is not stored by this site. If the report cannot be generated after payment, use the retry button or reply
        to your PayPal receipt; failed deliveries are refunded. <a href="/premium-terms">Price, delivery, refund and privacy terms</a>.
      </p>
    </section>
  );
}
