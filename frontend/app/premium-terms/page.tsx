import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { Footer } from "@/components/shell/footer";
import { Navigation } from "@/components/shell/navigation";
import { premiumAutomatedCheckoutEnabled } from "@/lib/revenue-experiment";

export const metadata: Metadata = {
  title: "Premium Review Terms · Resume Keyword Screener",
  description: "Price, delivery, refund and privacy terms for the optional $9 Premium Tailored Resume Review.",
  alternates: { canonical: "/premium-terms" },
  robots: { index: false, follow: false },
};

export default function PremiumTermsPage() {
  if (!premiumAutomatedCheckoutEnabled()) notFound();
  return (
    <>
      <Navigation />
      <main id="main-content"><article className="prose-page shell">
        <Link href="/" className="back-link">← Back to the screener</Link>
        <p className="eyebrow">Premium Tailored Resume Review</p>
        <h1>Terms for the optional $9 review.</h1>
        <p>The free screener stays free. These terms apply only if you buy the one-time review.</p>
        <h2>What you get</h2>
        <p>A PDF for one résumé, one job description and one analysis mode: an ordered improvement plan, application-readiness
          checks, prioritized review items, fill-in-the-blank bullet templates, evidence-backed strengths and the
          deterministic keyword-coverage result (<Link href="/premium-sample">see a sample</Link>). It measures keyword overlap. It does not predict interviews, hiring
          decisions or applicant-tracking-system outcomes, and it does not rewrite your résumé.</p>
        <h2>Price and payment</h2>
        <p>$9.00 USD, one time, no subscription, processed by PayPal. Each payment is tied to the exact résumé, job
          description and analysis mode analyzed. If you are accidentally charged twice for the same documents, the
          duplicate is refunded.</p>
        <h2>Delivery</h2>
        <p>After you approve the payment in PayPal, return to the tab where you ran the analysis. The server confirms
          the payment with PayPal and the PDF downloads in that tab, usually within a minute. You can download it again
          from the same tab. If that tab was closed, run the free analysis again with the same files and analysis mode and
          enter the recovery code shown on the PayPal return page. If a recovery code stops working, email the support address with your PayPal transaction ID.</p>
        <h2>Refunds</h2>
        <ul>
          <li>If the report cannot be generated after a confirmed payment, email the support address shown at checkout
            with your recovery code (PayPal order ID) or PayPal transaction ID, and the payment is refunded in full.</li>
          <li>Otherwise you may request a refund within 7 days of purchase at the same address.</li>
        </ul>
        <p>Refunds are issued through PayPal to the original payment method. A refunded payment can no longer unlock the report.</p>
        <h2>Your data</h2>
        <p>See the <Link href="/privacy">privacy page</Link>. In short: no card details reach this site, no document text
          is sent to PayPal, and the server keeps no copy of your documents or the report.</p>
      </article></main>
      <Footer />
    </>
  );
}
