import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

const { mockUseQuery } = vi.hoisted(() => ({ mockUseQuery: vi.fn() }));

vi.mock("@tanstack/react-query", () => ({
  useQuery: (options: { queryKey?: string[] }) => mockUseQuery(options),
}));
vi.mock("@/lib/api", () => ({ apiGet: vi.fn() }));
vi.mock("@/components/layout/AppLayout", () => ({
  default: ({ children }: { children: React.ReactNode }) => <main>{children}</main>,
}));
vi.mock("@/components/Skeleton", () => ({ default: () => <div /> }));

import OptionsMarketPage from "@/app/markets/options-market/page";

describe("Options market data integrity", () => {
  it("renders exact call/put, open-interest, and moneyness aggregates from the feed", () => {
    mockUseQuery.mockImplementation(({ queryKey }: { queryKey?: string[] }) => {
      if (queryKey?.includes("live-symbols")) {
        return {
          isLoading: false,
          data: {
            data: [
              {
                symbol: "فولاد",
                contracts: 10,
                volume: 100_000,
                price: 1_000,
                call_contracts: 4,
                put_contracts: 6,
                call_volume: 30_000,
                put_volume: 70_000,
                open_interest: 1_200,
                itm_contracts: 3,
                atm_contracts: 4,
                otm_contracts: 3,
              },
            ],
          },
        };
      }
      return { data: undefined };
    });

    render(<OptionsMarketPage />);

    expect(screen.getByText("۳۰٬۰۰۰")).toBeInTheDocument();
    expect(screen.getByText("۷۰٬۰۰۰")).toBeInTheDocument();
    expect(screen.getByText("۱٬۲۰۰")).toBeInTheDocument();
    expect(screen.getByText(/ITM \(در سود\)/)).toBeInTheDocument();
    expect(screen.getAllByText("۳")).toHaveLength(2);
  });

  it("does not present partial aggregate fields as whole-market totals", () => {
    mockUseQuery.mockImplementation(({ queryKey }: { queryKey?: string[] }) => {
      if (queryKey?.includes("live-symbols")) {
        return {
          isLoading: false,
          data: {
            data: [
              {
                symbol: "فولاد",
                contracts: 2,
                volume: 20,
                price: 1_000,
                call_volume: 10,
                put_volume: 10,
                open_interest: 4,
                itm_contracts: 1,
                atm_contracts: 1,
                otm_contracts: 0,
              },
              {
                symbol: "شستا",
                contracts: 2,
                volume: 20,
                price: 1_000,
                call_volume: 10,
                // This record is incomplete and must not be silently treated as zero.
              },
            ],
          },
        };
      }
      return { data: undefined };
    });

    render(<OptionsMarketPage />);

    expect(screen.getByText("ارزش معاملات اختیار خریدها").parentElement).toHaveTextContent("—");
    expect(screen.getByText("ارزش معاملات اختیار فروش‌ها").parentElement).toHaveTextContent("—");
    expect(screen.getByText("داده در فید نیست")).toBeInTheDocument();
    expect(screen.getByText(/دادهٔ strike، نوع قرارداد و قیمت پایه/)).toBeInTheDocument();
  });
});
