import { describe, expect, it } from "vitest";
import { validateLedgerInput } from "@/components/alerts/ledger-validation";

describe("ledger input validation", () => {
  it("requires positive executed trade fields instead of coercing blanks to zero", () => {
    expect(validateLedgerInput("buy", { symbol: "", quantity: "", price: "", fees: "" })).toBe(
      "نماد، تعداد و قیمت اجراشده را وارد کنید.",
    );
    expect(validateLedgerInput("buy", { symbol: "فولاد", quantity: "10", price: "12000", fees: "" })).toBeNull();
  });

  it("requires a positive amount for deposits and withdrawals", () => {
    expect(validateLedgerInput("deposit", { amount: "" })).toBe("مبلغ را به‌صورت عدد مثبت وارد کنید.");
    expect(validateLedgerInput("withdrawal", { amount: "1000000" })).toBeNull();
  });
});

