import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import PremiumTermsPage from "@/app/premium-terms/page";

describe("premium terms page", () => {
  it("states price, refunds, no outcome promises and payment privacy", () => {
    render(<PremiumTermsPage />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("$9");
    expect(screen.getByRole("heading", { name: "Refunds" })).toBeInTheDocument();
    expect(screen.getByText(/full refund on request/i)).toBeInTheDocument();
    expect(screen.getByText(/does not predict interviews/i)).toBeInTheDocument();
    expect(screen.getByText(/never sees or stores your card/i)).toBeInTheDocument();
  });
});
