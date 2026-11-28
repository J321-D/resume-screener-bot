import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  premiumPreview: vi.fn(),
  premiumCreateOrder: vi.fn(),
  premiumCapture: vi.fn(),
  premiumReport: vi.fn(),
}));
vi.mock("@/lib/api", () => api);

import { PremiumAutomatedCheckout } from "@/components/revenue/premium-automated-checkout";
import { premiumAutomatedCheckoutEnabled } from "@/lib/revenue-experiment";

const inputs = { analysisMode: "Skills-focused analysis", resumeFiles: [], resumeText: "r", jobFile: null, jobText: "j" } as never;

describe("automated premium checkout", () => {
  beforeEach(() => {
    api.premiumPreview.mockResolvedValue({ analysis_digest: "a".repeat(32), price_usd: "9.00", priority_items_total: 7,
      priority_items_preview: ["Review GMP", "Review DOE"], strength_items_total: 4, sandbox: true });
    api.premiumCreateOrder.mockResolvedValue({ order_id: "ORDER000001", approve_url: "https://www.sandbox.paypal.com/checkoutnow?token=ORDER000001" });
    api.premiumCapture.mockResolvedValue({ delivery_token: "tok" });
    api.premiumReport.mockResolvedValue(new Blob(["%PDF"], { type: "application/pdf" }));
    vi.spyOn(window, "open").mockReturnValue(null);
    globalThis.URL.createObjectURL = vi.fn(() => "blob:x");
    globalThis.URL.revokeObjectURL = vi.fn();
  });
  afterEach(() => vi.clearAllMocks());

  it("is off unless the flag is exactly 1", () => {
    expect(premiumAutomatedCheckoutEnabled(undefined)).toBe(false);
    expect(premiumAutomatedCheckoutEnabled("true")).toBe(false);
    expect(premiumAutomatedCheckoutEnabled("1")).toBe(true);
  });

  it("previews, pays in a new tab, captures, delivers, and never touches browser storage", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    expect(await screen.findByText(/7 prioritized review items/)).toBeInTheDocument();
    expect(screen.getByText(/SANDBOX TEST MODE/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Pay \$9 with PayPal/ }));
    await waitFor(() => expect(window.open).toHaveBeenCalledWith(expect.stringContaining("sandbox.paypal.com"), "_blank", "noopener"));
    fireEvent.click(await screen.findByRole("button", { name: /get my report/ }));
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalledWith(inputs, "tok"));
    expect(api.premiumCapture).toHaveBeenCalledWith("ORDER000001", "a".repeat(32));
    expect(await screen.findByRole("button", { name: /Download the report again/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Download the report again/ }));
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalledTimes(2));
    expect(api.premiumCapture).toHaveBeenCalledTimes(1);
    expect(setItem).not.toHaveBeenCalled();
  });

  it("shows the server error and keeps the buyer able to retry when capture fails", async () => {
    api.premiumCapture.mockRejectedValueOnce({ code: "NOT_PAID", message: "Payment is not complete." });
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    fireEvent.click(await screen.findByRole("button", { name: /Pay \$9/ }));
    fireEvent.click(await screen.findByRole("button", { name: /get my report/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Payment is not complete.");
    expect(screen.getByRole("button", { name: /get my report/ })).toBeInTheDocument();
  });

  it("recovers a paid order after the original tab was closed", async () => {
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    fireEvent.click(await screen.findByText("Already paid?"));
    fireEvent.change(screen.getByLabelText(/Recovery code/), { target: { value: "order000009" } });
    fireEvent.click(screen.getByRole("button", { name: "Get my report" }));
    await waitFor(() => expect(api.premiumCapture).toHaveBeenCalledWith("ORDER000009", "a".repeat(32)));
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalledWith(inputs, "tok"));
    expect(api.premiumCreateOrder).not.toHaveBeenCalled();
  });

  it("renders nothing for stale results", () => {
    const { container } = render(<PremiumAutomatedCheckout inputs={inputs} stale />);
    expect(container).toBeEmptyDOMElement();
    expect(api.premiumPreview).not.toHaveBeenCalled();
  });
});
