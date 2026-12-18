export function getAlertCreationNotice(response: unknown): string {
  if (typeof response === "object" && response !== null && "data" in response) {
    const data = (response as { data?: unknown }).data;
    if (
      typeof data === "object" &&
      data !== null &&
      "symbol_resolvable" in data &&
      (data as { symbol_resolvable?: unknown }).symbol_resolvable === false
    ) {
      return "هشدار ثبت شد، اما نماد در منبع داده پیدا نشد و ممکن است فعال نشود";
    }
  }
  return "هشدار با موفقیت ایجاد شد";
}
