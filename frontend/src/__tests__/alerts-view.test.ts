import { describe, expect, it } from "vitest";
import { getAlertCreationNotice } from "@/app/alerts/alerts-view";

describe("alert creation notice", () => {
  it("warns when the backend cannot resolve the symbol", () => {
    const notice = getAlertCreationNotice({ data: { symbol_resolvable: false } });

    expect(notice).toContain("ثبت شد");
    expect(notice).toContain("ممکن است فعال نشود");
  });

  it("uses the normal success message for a resolved symbol or legacy response", () => {
    expect(getAlertCreationNotice({ data: { symbol_resolvable: true } })).toBe(
      "هشدار با موفقیت ایجاد شد",
    );
    expect(getAlertCreationNotice({ success: true })).toBe("هشدار با موفقیت ایجاد شد");
  });
});
