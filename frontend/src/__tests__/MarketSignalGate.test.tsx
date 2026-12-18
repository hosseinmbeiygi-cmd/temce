import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import MarketSignalGate from "@/components/MarketSignalGate";
import {
  evaluateProductSignal,
  evaluateProductSignalFromMarket,
  fetchAuthoritativeOptionSnapshot,
} from "@/lib/options-api";

vi.mock("@/lib/options-api", () => ({
  evaluateProductSignal: vi.fn(),
  evaluateProductSignalFromMarket: vi.fn(),
  fetchAuthoritativeOptionSnapshot: vi.fn(),
}));

describe("MarketSignalGate", () => {
  it("does not expose client-entered accuracy counts as signal evidence", () => {
    render(<MarketSignalGate assetClass="option" />);

    expect(screen.queryByText("برد")).not.toBeInTheDocument();
    expect(screen.queryByText("کل نمونه")).not.toBeInTheDocument();
    expect(screen.getByText(/فقط snapshot امضاشدهٔ سرور/)).toBeInTheDocument();
  });

  it("collects the actual option contract inputs before validation", () => {
    render(<MarketSignalGate assetClass="option" />);

    expect(screen.getByLabelText("نوع اختیار")).toBeInTheDocument();
    expect(screen.getByLabelText("قیمت اعمال")).toBeInTheDocument();
    expect(screen.getByLabelText("قیمت دارایی پایه")).toBeInTheDocument();
    expect(screen.getByLabelText("سررسید")).toBeInTheDocument();
    expect(screen.getByLabelText("Bid")).toBeInTheDocument();
    expect(screen.getByLabelText("Ask")).toBeInTheDocument();
    expect(screen.getByLabelText("IV")).toBeInTheDocument();
  });

  it("sends the entered option terms to the server gate", async () => {
    const evaluate = vi.mocked(evaluateProductSignal);
    evaluate.mockResolvedValue({ data: null } as never);
    render(<MarketSignalGate assetClass="option" />);

    fireEvent.change(screen.getByLabelText("نوع اختیار"), { target: { value: "put" } });
    fireEvent.change(screen.getByLabelText("قیمت اعمال"), { target: { value: "123" } });
    fireEvent.change(screen.getByLabelText("قیمت دارایی پایه"), { target: { value: "125" } });
    fireEvent.change(screen.getByLabelText("سررسید"), { target: { value: "2027-06-30" } });
    fireEvent.change(screen.getByLabelText("Bid"), { target: { value: "4.2" } });
    fireEvent.change(screen.getByLabelText("Ask"), { target: { value: "4.5" } });
    fireEvent.change(screen.getByLabelText("IV"), { target: { value: "0.42" } });
    fireEvent.click(screen.getByRole("button", { name: "تأیید شرایط و تولید سیگنال" }));

    await waitFor(() => expect(evaluate).toHaveBeenCalled());
    expect(evaluate).toHaveBeenLastCalledWith(
      expect.objectContaining({
        snapshot: expect.objectContaining({
          option_type: "put",
          strike: 123,
          underlying_price: 125,
          expiry: "2027-06-30",
          bid: 4.2,
          ask: 4.5,
          implied_volatility: 0.42,
        }),
      }),
    );
  });

  it("uses the signed server snapshot when it is available", async () => {
    const evaluate = vi.mocked(evaluateProductSignal);
    const fetchSnapshot = vi.mocked(fetchAuthoritativeOptionSnapshot);
    evaluate.mockResolvedValue({ data: null } as never);
    fetchSnapshot.mockResolvedValue({
      data: {
        snapshot: {
          asset_class: "option",
          symbol: "اختیار-سرور",
          source: "brsapi_option_snapshots",
          observed_at: "2026-12-05T07:00:00+00:00",
          status: "confirmed",
          last_price: 4.5,
          trend_strength: 0.01,
          risk_reward: null,
          liquidity_score: 1,
          option_type: "call",
          strike: 100,
          underlying_price: 102,
          expiry: "2027-06-30",
          bid: 4.2,
          ask: 4.5,
          implied_volatility: null,
        },
        snapshot_signature: "signed-by-server",
      },
    } as never);
    render(<MarketSignalGate assetClass="option" />);

    fireEvent.change(screen.getByLabelText("نماد"), { target: { value: "اختیار-سرور" } });
    fireEvent.click(screen.getByRole("button", { name: "بارگذاری snapshot معتبر بازار" }));
    await waitFor(() => expect(fetchSnapshot).toHaveBeenCalledWith("اختیار-سرور"));
    fireEvent.click(screen.getByRole("button", { name: "تأیید شرایط و تولید سیگنال" }));

    await waitFor(() => expect(evaluate).toHaveBeenCalled());
    expect(evaluate).toHaveBeenLastCalledWith(
      expect.objectContaining({
        snapshot_signature: "signed-by-server",
        snapshot: expect.objectContaining({
          source: "brsapi_option_snapshots",
          status: "confirmed",
          last_price: 4.5,
        }),
      }),
    );
  });

  it("can generate a verdict directly from the server market snapshot", async () => {
    const fromMarket = vi.mocked(evaluateProductSignalFromMarket);
    fromMarket.mockResolvedValue({
      data: {
        product: "market-signal-product",
        asset_class: "option",
        symbol: "اختیار-بازار",
        signal: "no_entry",
        entry_allowed: false,
        evidence_score: null,
        blocked_reasons: ["authoritative_snapshot_unavailable"],
        validation: {
          accuracy: null,
          accuracy_target: 0.7,
          accuracy_gate: "invalid",
          sample_size: 0,
          data_status: "unavailable",
        },
        trade_plan: null,
        disclaimer: "disclaimer",
      },
    } as never);

    render(<MarketSignalGate assetClass="option" />);
    fireEvent.change(screen.getByLabelText("نماد"), { target: { value: "اختیار-بازار" } });
    fireEvent.click(screen.getByRole("button", { name: "تولید سیگنال از دادهٔ بازار" }));

    await waitFor(() => expect(fromMarket).toHaveBeenCalledWith({
      symbol: "اختیار-بازار",
      asset_class: "option",
      target_accuracy: 0.7,
      minimum_accuracy_sample: 30,
    }));
    expect(await screen.findByText(/برای این نماد/)).toBeInTheDocument();
  });

  it("can generate a gold verdict directly from the server market snapshot", async () => {
    const fromMarket = vi.mocked(evaluateProductSignalFromMarket);
    fromMarket.mockResolvedValue({
      data: {
        product: "market-signal-product",
        asset_class: "gold",
        symbol: "IR_GOLD_18K",
        signal: "no_entry",
        entry_allowed: false,
        evidence_score: null,
        blocked_reasons: ["authoritative_snapshot_unavailable"],
        validation: {
          accuracy: null,
          accuracy_target: 0.7,
          accuracy_gate: "invalid",
          sample_size: 0,
          data_status: "unavailable",
        },
        trade_plan: null,
        disclaimer: "disclaimer",
      },
    } as never);

    render(<MarketSignalGate assetClass="gold" />);
    fireEvent.click(screen.getByRole("button", { name: "تولید سیگنال از دادهٔ بازار" }));

    await waitFor(() => expect(fromMarket).toHaveBeenCalledWith({
      symbol: "IR_GOLD_18K",
      asset_class: "gold",
      target_accuracy: 0.7,
      minimum_accuracy_sample: 30,
    }));
    expect(await screen.findByText(/برای این نماد/)).toBeInTheDocument();
  });

  it("renders missing option conditions as no-entry reasons on the same page", async () => {
    const evaluate = vi.mocked(evaluateProductSignal);
    evaluate.mockResolvedValue({
      data: {
        product: "market-signal-product",
        asset_class: "option",
        symbol: "اختیار-ناقص",
        signal: "no_entry",
        entry_allowed: false,
        evidence_score: null,
        blocked_reasons: ["risk_free_rate_unavailable", "trade_plan_unavailable", "signal_tracking_unavailable"],
        validation: {
          accuracy: null,
          accuracy_target: 0.7,
          accuracy_gate: "insufficient_sample",
          sample_size: 0,
          data_status: "blocked",
        },
        trade_plan: null,
        disclaimer: "disclaimer",
      },
    } as never);

    render(<MarketSignalGate assetClass="option" />);
    fireEvent.click(screen.getByRole("button", { name: "تأیید شرایط و تولید سیگنال" }));

    expect(await screen.findByText(/نرخ بدون‌ریسک معتبر/)).toBeInTheDocument();
    expect(screen.getByText(/طرح معامله شامل ورود/)).toBeInTheDocument();
    expect(screen.getByText(/ثبت outcome سیگنال/)).toBeInTheDocument();
  });
});
