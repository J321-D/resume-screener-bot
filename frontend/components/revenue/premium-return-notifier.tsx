"use client";

import { useEffect, useState } from "react";

/**
 * Tells the original analysis tab (same origin) that PayPal approval returned, and shows the order id
 * as a recovery code in case that tab was closed. Sends and shows only the order id.
 */
export function PremiumReturnNotifier() {
  const [code, setCode] = useState<string | null>(null);
  useEffect(() => {
    const orderId = new URLSearchParams(window.location.search).get("token");
    if (!orderId || !/^[A-Z0-9]{8,64}$/.test(orderId)) return;
    setCode(orderId);
    if (typeof BroadcastChannel === "undefined") return;
    const channel = new BroadcastChannel("rks-premium");
    channel.postMessage({ orderId });
    channel.close();
  }, []);
  if (!code) return null;
  return (
    <p>
      Recovery code: <strong><code>{code}</code></strong>. If you closed the original tab, run the free analysis again
      with the same files and analysis mode, then choose &ldquo;Already paid?&rdquo; and enter this code. Using the code
      never charges you again.
    </p>
  );
}
