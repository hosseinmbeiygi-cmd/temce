import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";

const { apiGet } = vi.hoisted(() => ({ apiGet: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiGet }));
vi.mock("@/lib/options-api", () => ({
  runOptionsBacktest: vi.fn(),
}));

import BacktestTab from "@/app/options/components/tabs/BacktestTab";

describe("Options BacktestTab", () => {
  it("renders strategies returned by the server in the strategy selector", async () => {
    apiGet.mockResolvedValueOnce({
      success: true,
      data: [
        {
          id: "bull_call_spread",
          name: "Bull Call Spread",
          name_fa: "اسپرد خرید صعودی",
          category: "directional",
          market: "tsetmc",
          risk: "limited",
          legs: 2,
        },
      ],
    });

    render(<BacktestTab />);

    await waitFor(() => {
      expect(screen.getByRole("option", { name: "اسپرد خرید صعودی" })).toBeInTheDocument();
    });
  });
});
