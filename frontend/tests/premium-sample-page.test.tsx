import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ notFound: () => { throw new Error("NEXT_NOT_FOUND"); }, usePathname: () => "/premium-sample" }));

describe("premium sample page", () => {
  afterEach(() => { vi.unstubAllEnvs(); vi.resetModules(); });

  it("is hidden while the automated checkout is off", async () => {
    vi.stubEnv("NEXT_PUBLIC_PREMIUM_AUTOMATED_CHECKOUT", "0");
    const { default: Page } = await import("@/app/premium-sample/page");
    expect(() => Page()).toThrow("NEXT_NOT_FOUND");
  });

  it("states the limits honestly and links a fictional sample", async () => {
    vi.stubEnv("NEXT_PUBLIC_PREMIUM_AUTOMATED_CHECKOUT", "1");
    const { default: Page } = await import("@/app/premium-sample/page");
    render(<Page />);
    expect(screen.getByRole("link", { name: /sample Premium Review/i })).toHaveAttribute("href", "/premium-report-sample.pdf");
    expect(screen.getByText(/fictional/i)).toBeInTheDocument();
    expect(screen.getByRole("row", { name: /Rewrites your résumé No No/ })).toBeInTheDocument();
  });
});
