import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({
  premiumPreview: vi.fn(),
  premiumCreateOrder: vi.fn(),
  premiumCapture: vi.fn(),
  premiumReport: vi.fn(),
  premiumRecover: vi.fn(),
}));
vi.mock("@/lib/api", () => api);

import { PremiumAutomatedCheckout } from "@/components/revenue/premium-automated-checkout";
import { premiumAutomatedCheckoutEnabled } from "@/lib/revenue-experiment";

const inputs = { analysisMode: "Skills-focused analysis", resumeFiles: [], resumeText: "r", jobFile: null, jobText: "j" } as never;

let tabStub: { opener: unknown; location: { href: string }; close: ReturnType<typeof vi.fn> };

describe("automated premium checkout", () => {
  beforeEach(() => {
    api.premiumPreview.mockResolvedValue({ analysis_digest: "a".repeat(32), price_usd: "9.00", priority_items_total: 7,
      priority_items_preview: ["Review GMP", "Review DOE"], strength_items_total: 4, sandbox: true, support_email: "help@example.com" });
    api.premiumCreateOrder.mockResolvedValue({ order_id: "ORDER000001", approve_url: "https://www.sandbox.paypal.com/checkoutnow?token=ORDER000001" });
    api.premiumCapture.mockResolvedValue({ delivery_token: "tok" });
    api.premiumReport.mockResolvedValue(new Blob(["%PDF"], { type: "application/pdf" }));
    api.premiumRecover.mockResolvedValue({ delivery_token: "fresh" });
    tabStub = { opener: {}, location: { href: "" }, close: vi.fn() };
    vi.spyOn(window, "open").mockReturnValue(tabStub as unknown as Window);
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
    expect(window.open).toHaveBeenCalledWith("about:blank", "_blank");  // opened synchronously inside the click
    await waitFor(() => expect(tabStub.location.href).toContain("sandbox.paypal.com"));
    expect(tabStub.opener).toBeNull();
    expect(screen.getByRole("link", { name: "help@example.com" })).toBeInTheDocument();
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
    await waitFor(() => expect(api.premiumRecover).toHaveBeenCalledWith(inputs, "ORDER000009"));
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalledWith(inputs, "fresh"));
    expect(api.premiumCreateOrder).not.toHaveBeenCalled();
    expect(api.premiumCapture).not.toHaveBeenCalled();
  });

  it("shows why the review is not for sale, with no retry or price, but keeps paid-order recovery", async () => {
    api.premiumPreview.mockRejectedValue({ code: "USE_SKILLS_FOCUSED", message: "Switch the analysis mode to Skills-focused." });
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Skills-focused");
    expect(screen.queryByRole("button", { name: "Retry preview" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Pay \$9/ })).toBeNull();
    expect(screen.queryByText(/one time/)).toBeNull();
    fireEvent.click(screen.getByText("Already paid?"));
    fireEvent.change(screen.getByLabelText(/Recovery code/), { target: { value: "ORDER000010" } });
    fireEvent.click(screen.getByRole("button", { name: "Get my report" }));
    await waitFor(() => expect(api.premiumRecover).toHaveBeenCalledWith(inputs, "ORDER000010"));
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalledWith(inputs, "fresh"));
  });

  it("after a no-preview recovery, downloading again works without a preview", async () => {
    api.premiumPreview.mockRejectedValue({ code: "NOT_USEFUL_FOR_THIS_JOB", message: "Nothing to review." });
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    fireEvent.click(await screen.findByText("Already paid?"));
    fireEvent.change(screen.getByLabelText(/Recovery code/), { target: { value: "ORDER000012" } });
    fireEvent.click(screen.getByRole("button", { name: "Get my report" }));
    fireEvent.click(await screen.findByRole("button", { name: "Download the report again" }));
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalledTimes(2));
    expect(api.premiumRecover).toHaveBeenCalledTimes(1);  // the existing token is reused, no second capture
  });

  it("a network preview failure still offers a retry", async () => {
    api.premiumPreview.mockRejectedValue({ code: "network_error", message: "x" });
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    expect(await screen.findByRole("button", { name: "Retry preview" })).toBeInTheDocument();
  });

  it("replaces an expired download link once, without charging again", async () => {
    api.premiumReport
      .mockRejectedValueOnce({ code: "TOKEN_EXPIRED", message: "expired" })
      .mockResolvedValue(new Blob(["%PDF"], { type: "application/pdf" }));
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    fireEvent.click(await screen.findByText("Already paid?"));
    fireEvent.change(screen.getByLabelText(/Recovery code/), { target: { value: "ORDER000011" } });
    api.premiumRecover.mockResolvedValueOnce({ delivery_token: "old" }).mockResolvedValueOnce({ delivery_token: "new" });
    fireEvent.click(screen.getByRole("button", { name: "Get my report" }));
    await waitFor(() => expect(api.premiumReport).toHaveBeenLastCalledWith(inputs, "new"));
    expect(api.premiumReport).toHaveBeenCalledTimes(2);
    expect(api.premiumCreateOrder).not.toHaveBeenCalled();
    expect(await screen.findByRole("button", { name: "Download the report again" })).toBeInTheDocument();
  });

  it("never starts two captures at once", async () => {
    let release!: (v: { delivery_token: string }) => void;
    api.premiumCapture.mockImplementationOnce(() => new Promise((r) => { release = r; }));
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    fireEvent.click(await screen.findByRole("button", { name: /Pay \$9/ }));
    const button = await screen.findByRole("button", { name: /get my report/ });
    fireEvent.click(button);
    fireEvent.click(button);
    release({ delivery_token: "tok" });
    await waitFor(() => expect(api.premiumReport).toHaveBeenCalled());
    expect(api.premiumCapture).toHaveBeenCalledTimes(1);
  });

  it("shows a fallback PayPal link and never claims 'not charged' on network failure", async () => {
    vi.mocked(window.open).mockReturnValue(null);
    api.premiumCapture.mockRejectedValueOnce({ code: "network_error", message: "The analysis service is unavailable." });
    render(<PremiumAutomatedCheckout inputs={inputs} stale={false} />);
    fireEvent.click(await screen.findByRole("button", { name: /Pay \$9/ }));
    expect(await screen.findByRole("link", { name: "Open PayPal" })).toHaveAttribute("href", expect.stringContaining("sandbox.paypal.com"));
    fireEvent.click(screen.getByRole("button", { name: /get my report/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/do not pay again/i);
    expect(alert).not.toHaveTextContent(/not been charged/i);
  });

  it("renders nothing for stale results", () => {
    const { container } = render(<PremiumAutomatedCheckout inputs={inputs} stale />);
    expect(container).toBeEmptyDOMElement();
    expect(api.premiumPreview).not.toHaveBeenCalled();
  });
});
