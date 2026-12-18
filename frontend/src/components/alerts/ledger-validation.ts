type LedgerFields = {
  symbol?: string;
  quantity?: string;
  price?: string;
  fees?: string;
  amount?: string;
};

const positive = (value: string | undefined): boolean => {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0;
};

export function validateLedgerInput(entryType: string, fields: LedgerFields): string | null {
  if (entryType === "buy" || entryType === "sell") {
    if (!fields.symbol?.trim() || !positive(fields.quantity) || !positive(fields.price)) {
      return "نماد، تعداد و قیمت اجراشده را وارد کنید.";
    }
    const fees = fields.fees === undefined || fields.fees.trim() === "" ? 0 : Number(fields.fees);
    if (!Number.isFinite(fees) || fees < 0) return "کارمزد باید عددی صفر یا بزرگ‌تر باشد.";
    return null;
  }

  return positive(fields.amount) ? null : "مبلغ را به‌صورت عدد مثبت وارد کنید.";
}

