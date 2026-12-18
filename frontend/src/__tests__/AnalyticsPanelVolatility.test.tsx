import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";

const mocks = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiGet: mocks.apiGet, apiPost: mocks.apiPost }));

import AnalyticsPanel from "@/app/options/components/AnalyticsPanel";
import type { VolatilityAnalysis } from "@/app/options/components/types";

function volatilityResponse(overrides: Partial<VolatilityAnalysis> = {}): { success: boolean; data: VolatilityAnalysis } {
  return {
    success: true,
    data: {
      average_iv: 30.6,
      historical_vol: 35.0,
      iv_hv_spread: -4.4,
      iv_higher: false,
      has_smile: false,
      iv_surface: [{ strike: 1000, type: "call", iv: 30.6, moneyness: 1.0 }],
      interpretation: "نوسان ضمنی نزدیک به تاریخی - قیمت‌گذاری منطقی",
      ...overrides,
    },
  };
}

function renderPanel(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

// The analyze label is currently JSX text with literal \u escapes; accept it and the decoded Persian label.
const ANALYZE_BUTTON = /تحلیل نوسان|\\u062a\\u062d\\u0644\\u06cc\\u0644 \\u0646\\u0648\\u0633\\u0627\\u0646/;

async function runVolatilityAnalysis() {
  renderPanel(<AnalyticsPanel />);
  fireEvent.click(screen.getByRole("button", { name: "نوسان" }));
  fireEvent.click(screen.getByRole("button", { name: ANALYZE_BUTTON }));
  await screen.findByText(/قیمت‌گذاری منطقی/);
}

function cardValue(label: string) {
  return screen.getByText(label, { selector: "p" }).nextElementSibling?.textContent;
}

describe("AnalyticsPanel — volatility analysis", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows server IV and HV percentages at their real scale", async () => {
    mocks.apiPost.mockResolvedValue(volatilityResponse());
    await runVolatilityAnalysis();
    expect(cardValue("IV")).toBe("+30.60٪");
    expect(cardValue("HV")).toBe("+35.00٪");
  });

  it("sends the option list in the body and scalar parameters in the query", async () => {
    mocks.apiPost.mockResolvedValue(volatilityResponse());
    await runVolatilityAnalysis();
    expect(mocks.apiPost).toHaveBeenCalledWith(
      "/options/analytics/volatility?stock_price=1000&historical_vol=0.35",
      [{ strike: 1000, price: 80, type: "call" }],
    );
  });

  it("shows no IV value when no implied volatility converged", async () => {
    mocks.apiPost.mockResolvedValue(volatilityResponse({ average_iv: 0, iv_hv_spread: -35.0, iv_surface: [] }));
    await runVolatilityAnalysis();
    expect(cardValue("IV")).toBe("—");
    expect(cardValue("HV")).toBe("+35.00٪");
  });
});
