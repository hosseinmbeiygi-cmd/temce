import type { FundRow } from "@/lib/fund-queries";

/** Threshold alerts evaluate the traded quote, not the separately published NAV. */
export function getFundAlertEntry(fund: Pick<FundRow, "price_last">): number | undefined {
  return typeof fund.price_last === "number" && fund.price_last > 0 ? fund.price_last : undefined;
}

