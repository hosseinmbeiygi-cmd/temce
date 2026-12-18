import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import SignalCard from "@/components/signals/SignalCard";
import type { EnrichedSignal } from "@/lib/types";

function signal(overrides: Partial<EnrichedSignal> & { is_actionable?: boolean }): EnrichedSignal & { is_actionable?: boolean } {
  return {
    symbol: "فولاد",
    name: "فولاد مبارکه",
    market: "stock",
    direction: "buy",
    timeframe: "daily",
    entry_zone: "100 تا 101",
    stop_loss: "95",
    targets: "110 | 115",
    risk_reward: "۱ به ۲",
    position_sizing: "۳٪",
    confirmation_condition: "تأیید کندل",
    reason: "روند صعودی",
    invalidation: "شکست حمایت",
    trailing_stop: "دنبال‌کننده",
    price: 100,
    change_pct: 1,
    rule_score: 80,
    ml_score: 0.8,
    boosted_score: 82,
    ml_influence_pct: 20,
    confidence: 0.8,
    calibration_level: "high",
    confidence_factors: {},
    confidence_notes: [],
    vote_strategy: "rule_only",
    vote_direction_scores: { buy: 1 },
    source: "test",
    created_at: "2026-12-06T09:15:00+03:30",
    ...overrides,
  };
}

describe("SignalCard candle lifecycle", () => {
  it("does not offer an alert for an unconfirmed directional signal", () => {
    render(<SignalCard signal={signal({ is_actionable: false })} />);

    expect(screen.queryByRole("button", { name: /هشدار/ })).not.toBeInTheDocument();
    expect(screen.getByText("در انتظار تأیید کندل")).toBeInTheDocument();
  });

  it("offers an alert for a server-confirmed directional signal", () => {
    render(<SignalCard signal={signal({ is_actionable: true, execution_status: "tradable" })} />);

    expect(screen.getByRole("button", { name: /هشدار/ })).toBeInTheDocument();
    expect(screen.queryByText("در انتظار تأیید کندل")).not.toBeInTheDocument();
  });

  it("does not offer an alert for a confirmed signal on a halted symbol", () => {
    render(<SignalCard signal={signal({ is_actionable: true, execution_status: "halted" })} />);

    expect(screen.queryByRole("button", { name: /هشدار/ })).not.toBeInTheDocument();
    expect(screen.getByText("نماد متوقف؛ قابل اجرا نیست")).toBeInTheDocument();
  });

  it("distinguishes a decision-blocked signal from an unconfirmed candle", () => {
    render(<SignalCard signal={signal({
      is_actionable: false,
      confirmation_status: "confirmed",
      bar_confirmed: true,
      execution_status: "tradable",
      decision_verdict: "decision_blocked",
      decision_grade: "BLOCKED",
    })} />);

    expect(screen.queryByRole("button", { name: /هشدار/ })).not.toBeInTheDocument();
    expect(screen.getByText("تصمیم نهایی آزاد نشده")).toBeInTheDocument();
    expect(screen.queryByText("در انتظار تأیید کندل")).not.toBeInTheDocument();
  });
});

it("shows no signal and blocks alerts when the data snapshot is stale", () => {
  render(<SignalCard signal={signal({
    is_actionable: false,
    actionability_reason: "stale_snapshot",
    execution_status: "tradable",
    bar_confirmed: true,
  })} />);
  expect(screen.getAllByText("بدون سیگنال").length).toBeGreaterThan(0);
  expect(screen.getAllByText("دادهٔ قدیمی").length).toBeGreaterThan(0);
});
