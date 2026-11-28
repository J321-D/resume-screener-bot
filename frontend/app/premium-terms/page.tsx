import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { premiumPaidCheckoutEnabled } from "@/lib/revenue-experiment";
import { Footer } from "@/components/shell/footer";
import { Navigation } from "@/components/shell/navigation";

export const metadata: Metadata = {
  title: "Premium Review Terms · Resume Keyword Screener",
  description: "Price, delivery, refund, revision and privacy terms for the optional $9 Premium Tailored Resume Review.",
  alternates: { canonical: "/premium-terms" },
  robots: { index: false, follow: false },
};

export default function PremiumTermsPage() {
  // DRAFT terms: hidden until fulfillment (G2) and payment matching (G4) actually exist.
  if (!premiumPaidCheckoutEnabled()) notFound();
  return (
    <>
      <Navigation />
      <main id="main-content"><article className="prose-page shell">
        <Link href="/" className="back-link">← Back to the screener</Link>
        <p className="eyebrow">Premium Tailored Resume Review</p>
        <h1>Terms for the optional $9 review.</h1>
        <p>The free screener stays free. These terms apply only if you choose to buy the one-time Premium Tailored Resume Review.</p>
        <h2>What you get</h2>
        <p>One report comparing one résumé with one job description, produced by the same deterministic keyword engine plus a prioritized list of evidence gaps. It measures keyword overlap. It does not predict interviews, hiring decisions or applicant-tracking-system outcomes, and it does not rewrite your résumé.</p>
        <h2>Price and payment</h2>
        <p>$9.00 USD, one time, no subscription. Payment is processed by PayPal; this site never sees or stores your card or bank details. Your PayPal receipt is your proof of purchase.</p>
        <h2>Delivery</h2>
        <p>When you check out you get a random Analysis code to enter in PayPal. The report is released only after PayPal confirms the completed $9.00 payment and the code is matched, usually within 48 hours. If you have not received it within 72 hours, reply to your PayPal receipt or email the address in the site footer with your Analysis code.</p>
        <h2>Refunds</h2>
        <ul>
          <li>Not delivered within 72 hours of payment: full refund on request.</li>
          <li>Report does not match the description above (wrong document, missing sections): one free corrected report, or a full refund if you prefer.</li>
          <li>Any other reason: request a refund within 7 days of delivery and it will be refunded in full. No questions beyond confirming which payment.</li>
        </ul>
        <p>Refunds go back to the original PayPal payment method.</p>
        <h2>Your data</h2>
        <p>PayPal shares with us the name, email address, payment ID and Analysis code on your payment; we use them only to match and deliver your report and to handle refunds or support. Your résumé and job-description text are never sent to PayPal, and the Analysis code contains none of it. Payment records are kept as required for tax and accounting; email us to delete anything else. See also the <Link href="/privacy">privacy page</Link>.</p>
        <h2>Who sells this</h2>
        <p>An independent project by Jeffrey Dong, not affiliated with any employer, university or applicant-tracking-system vendor.</p>
      </article></main>
      <Footer />
    </>
  );
}
