import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import SignalsTab from "@/app/options/components/tabs/SignalsTab";
import { fetchOptionsSignals } from "@/lib/options-api";

vi.mock("@/lib/options-api", () => ({
  fetchOptionsSignals: vi.fn(),
}));

vi.mock("@/components/MarketSignalGate", () => ({
  default: () => <div data-testid="market-signal-gate" />,
}));

describe("SignalsTab", () => {
  it("shows no-entry when the guarded endpoint has no market chain", async () => {
    vi.mocked(fetchOptionsSignals).mockResolvedValue({
      success: true,
      signals: [],
      iv_rank: 50,
      status: "no_entry",
      reason: "market_chain_required",
      legal_disclaimer: "disclaimer",
    });

    render(<SignalsTab />);
    fireEvent.click(screen.getByRole("button", { name: "دریافت سیگنال" }));

    await waitFor(() => expect(fetchOptionsSignals).toHaveBeenCalledWith(
      expect.objectContaining({ guarded: true, underlying: undefined }),
    ));
    expect(await screen.findByText(/ورود مجاز نیست.*زنجیرهٔ معتبر بازار/)).toBeInTheDocument();
  });

  it("marks heuristic results as research-only and not actionable", async () => {
    vi.mocked(fetchOptionsSignals).mockResolvedValue({
      success: true,
      signals: [{
        strategy_id: "long_call",
        strategy_name_fa: "خرید کال",
        direction: "debit",
        market_bias: "bullish",
        underlying: "خودرو",
        entry_price: 100,
        take_profit: 120,
        stop_loss: 90,
        risk_reward: 2,
        confidence: 0.82,
        iv_rank: 50,
        liquidity_ok: true,
        iran_notes: [],
      }],
      iv_rank: 50,
      status: "research_only",
      legal_disclaimer: "disclaimer",
    });

    render(<SignalsTab />);
    fireEvent.click(screen.getByRole("button", { name: "دریافت سیگنال" }));

    expect(await screen.findByText(/تحلیل تحقیقاتی است؛ ورود مجاز نیست/)).toBeInTheDocument();
    expect(await screen.findByText("امتیاز 82%")) .toBeInTheDocument();
  });
});

