import { describe, expect, it } from "vitest";
import { isNavLeafAvailable, PLACEHOLDER_ROUTES } from "@/lib/nav-config";

describe("navigation availability", () => {
  it("marks every known placeholder route unavailable", () => {
    expect(PLACEHOLDER_ROUTES.size).toBe(24);
    for (const href of PLACEHOLDER_ROUTES) {
      expect(isNavLeafAvailable({ href })).toBe(false);
    }
  });

  it("keeps the private product's working routes available", () => {
    for (const href of ["/", "/options", "/markets/gold", "/paper-trading", "/screener"]) {
      expect(isNavLeafAvailable({ href })).toBe(true);
    }
  });
});
