import { describe, expect, it } from "vitest";
import { getFundAlertEntry } from "@/app/funds/funds-view";

describe("fund alert level", () => {
  it("uses the traded price because the evaluator does not compare NAV", () => {
    expect(getFundAlertEntry({ price_last: 12_500 })).toBe(12_500);
  });

  it("does not create an alert threshold for a missing or invalid quote", () => {
    expect(getFundAlertEntry({ price_last: null })).toBeUndefined();
    expect(getFundAlertEntry({ price_last: 0 })).toBeUndefined();
  });
});

