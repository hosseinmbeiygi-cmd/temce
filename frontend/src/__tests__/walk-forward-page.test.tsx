import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

const { apiPost } = vi.hoisted(() => ({ apiPost: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiPost }));
vi.mock("@/components/layout/AppLayout", () => ({
  default: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

import WalkForwardPage from "@/app/backtest/walk-forward/page";

const baseResult = {
  strategy: "moving_average_cross",
  best_params: { fast_period: 99 },
  oos_results: [],
  avg_oos_return: 3,
  avg_oos_sharpe: 0.1,
  consistency: 25,
  overfitting_score: 20,
  n_windows: 2,
};

afterEach(cleanup);

async function run(result: object) {
  apiPost.mockResolvedValueOnce({ success: true, data: result });
  render(<WalkForwardPage />);
  fireEvent.click(screen.getByRole("button", { name: /Walk-Forward/ }));
  await screen.findByText(/\u0622\u0632\u0645\u0648\u0646 \u0645\u0633\u062a\u0642\u0644 \u062c\u062f\u0627\u06af\u0627\u0646\u0647 \u0627\u0646\u062c\u0627\u0645 \u0646\u0634\u062f\u0647/);
}

describe("WalkForwardPage research results", () => {
  it("shows a train-only candidate and does not substitute the OOS winner", async () => {
    await run({ ...baseResult, candidate_params: { fast_period: 5 }, candidate_window: 2, candidate_selection: "latest_successful_training_fold" });
    expect(screen.getByText("fast_period: 5")).toBeInTheDocument();
    expect(screen.queryByText("fast_period: 99")).not.toBeInTheDocument();
  });

  it("does not display legacy best_params when the selection method is unknown", async () => {
    await run({ ...baseResult, n_windows_requested: 3 });
    expect(screen.queryByText("fast_period: 99")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/2.*3/);
  });
});
