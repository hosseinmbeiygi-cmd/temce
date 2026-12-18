// Codal routes must preserve stored identity and never invent a provider redirect.
const RESERVED_PAGE_SEGMENTS = new Set(["accounting", "analysis", "audit", "import"]);

export function isExactCodalFilingId(value: unknown): value is string {
  return typeof value === "string" && value !== "" && Array.from(value).length <= 50
    && value.trim() === value && !/^0+$/.test(value) && !/[\u0000-\u001f\u007f]/.test(value);
}

export function codalFilingDetailHref(value: unknown, source: "local" | "legacy"): string | null {
  if (!isExactCodalFilingId(value) || value === "." || value === ".." || /[/\\]/.test(value)
      || RESERVED_PAGE_SEGMENTS.has(value.toLowerCase())) return null;
  try {
    return `/codal/${encodeURIComponent(value)}?source=${source}`;
  } catch {
    return null;
  }
}

export function officialFilingLink(value: unknown): string {
  if (typeof value !== "string" || !value.trim() || /[\\\u0000-\u001f\u007f]/.test(value)) return "";
  try {
    const url = new URL(value.trim(), "https://codal.ir");
    if (url.protocol !== "https:" || url.port || url.username || url.password) return "";
    if (["codal.ir", "www.codal.ir"].includes(url.hostname) &&
        /^\/(?:Reports\/(?:Decision|Attachment)\.aspx|DownloadFile\.aspx)$/i.test(url.pathname)) return url.href;
    if (url.hostname === "excel.codal.ir" && /^\/service\//i.test(url.pathname)) return url.href;
  } catch {
    // Unverified URLs are intentionally not rendered as links.
  }
  return "";
}
