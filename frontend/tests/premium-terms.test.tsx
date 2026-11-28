import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import PremiumTermsPage from "@/app/premium-terms/page";

import { vi } from "vitest";

vi.mock("@/lib/revenue-experiment", () => ({ premiumPaidCheckoutEnabled: vi.fn(() => true) }));
vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  notFound: vi.fn(() => { throw new Error("NEXT_NOT_FOUND"); }),
}));

describe("premium terms page", () => {
  it("is hidden while paid checkout is disabled", async () => {
    const mod = await import("@/lib/revenue-experiment");
    vi.mocked(mod.premiumPaidCheckoutEnabled).mockReturnValueOnce(false);
    expect(() => PremiumTermsPage()).toThrow("NEXT_NOT_FOUND");
  });

  it("states price, refunds, no outcome promises and payment privacy", () => {
    render(<PremiumTermsPage />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("$9");
    expect(screen.getByRole("heading", { name: "Refunds" })).toBeInTheDocument();
    expect(screen.getByText(/full refund on request/i)).toBeInTheDocument();
    expect(screen.getByText(/does not predict interviews/i)).toBeInTheDocument();
    expect(screen.getByText(/never sees or stores your card/i)).toBeInTheDocument();
  });
});
