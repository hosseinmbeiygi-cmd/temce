"""Read-only, source-backed report for the Tehran market assistant."""
from __future__ import annotations

import asyncio
import math
import re
from datetime import date
from typing import Any

from services.single_symbol_report_backtest import run_baseline_backtest
from services.single_symbol_report_metrics import build_market_summary
from services.single_symbol_report_ml import run_baseline_ml
from services.tsetmc_client import TsetmcClient

CODE = re.compile(r"[1-9][0-9]{0,19}", re.ASCII)
LABEL = re.compile(r"[\w\u200c][\w\u200c .-]{0,49}")
TRANS = str.maketrans("يك", "یک")


def _norm(label: str) -> str:
    return " ".join(label.translate(TRANS).replace("\u200c", "").split()).casefold()


def _list(result, key):
    value = result.value if result.success and isinstance(result.value, dict) else {}
    rows = value.get(key)
    return rows if isinstance(rows, list) else []


def _day(value):
    s = str(value)
    try:
        if len(s) == 8 and s.isascii() and s.isdigit():
            return date(int(s[:4]), int(s[4:6]), int(s[6:])).isoformat()
    except ValueError:
        pass
    return None


def _num(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) and value >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def _result(text, status, **data):
    return {"text": text, "type": "analysis", "data": {"status": status, **data}}


def _fmt(value):
    return f"{value:,.2f}" if isinstance(value, (float, int)) else "ناموجود"


_FUND_NAV_SITES = {"65576885779918210": "https://modirfund.ir/"}
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _fund_nav_page(raw: str, url: str) -> dict | None:
    import html

    import jdatetime

    raw = re.sub(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>", " ", raw,
                 flags=re.IGNORECASE | re.DOTALL)
    plain = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", raw)).translate(_DIGITS).split())
    found = re.search(r"تاریخ انتشار\s+(\d{4}/\d{2}/\d{2})\s+(\d{2}:\d{2}:\d{2}).{0,420}?"
                      r"قیمت ابطال هر واحد\s*\(ریال\)\s+([0-9,٬]+)", plain)
    if not found:
        return None
    try:
        g = jdatetime.date(*map(int, found[1].split("/"))).togregorian().isoformat()
        value = int(found[3].replace(",", "").replace("٬", ""))
        if value <= 0:
            return None
        return {"date": g, "value": value, "kind": "redemption", "source": url,
                "published_at": g + "T" + found[2] + "+03:30"}
    except ValueError:
        return None


async def _fetch_fund_nav(code):
    import httpx

    url = _FUND_NAV_SITES.get(code)
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            response = await client.get(url)
        if response.status_code == 200 and len(response.content) < 1_000_000:
            return _fund_nav_page(response.text, url)
    except httpx.HTTPError:
        pass
    return None


def _publication_gate(ml: dict) -> dict:
    if not ml.get("forecast"):
        return ml
    evaluation = ml.get("evaluation") or {}
    model, base = evaluation.get("model") or {}, evaluation.get("naive") or {}
    score, benchmark = model.get("accuracy"), base.get("accuracy")
    gain = evaluation.get("balanced_accuracy_gain")
    # Direction is displayed only when both simple accuracy and a meaningful
    # balanced accuracy improvement support an experimental forecast.
    if score is None or benchmark is None or gain is None or score < benchmark or gain < 0.05:
        return {**ml, "model_status": ml["status"], "status": "no_demonstrated_skill",
                "forecast": None, "publication_reason": "weak_or_mixed_holdout_improvement"}
    return ml


async def build_single_symbol_report(symbol: str, *, client=None, fund_nav=None) -> dict:
    query = symbol.strip()
    if not LABEL.fullmatch(query):
        return _result("نام نماد یا کد رسمی معتبر نیست.", "invalid_symbol")
    external_nav_enabled = client is None
    client = client or TsetmcClient(timeout=7)
    if CODE.fullmatch(query):
        reply = await client.get_instrument_info(query)
        obj = reply.value.get("instrumentInfo") if reply.success and isinstance(reply.value, dict) else None
        candidates = [obj] if isinstance(obj, dict) and str(obj.get("insCode")) == query else []
    else:
        reply = await client.search_instruments(query)
        candidates = [r for r in _list(reply, "instrumentSearch")
                      if isinstance(r, dict) and _norm(str(r.get("lVal18AFC") or "")) == _norm(query)]
    matches = {str(r["insCode"]): r for r in candidates if CODE.fullmatch(str(r.get("insCode")))}
    if not reply.success:
        return _result("مرجع رسمی نماد پاسخ نداد؛ گزارش حدسی تولید نشد.", "source_unavailable")
    if len(matches) > 1:
        ids = sorted(matches)
        return _result("چند ابزار با همین نام پیدا شد. درخواست را با یکی از کدهای رسمی تکرار کن: "
                       + "، ".join(ids), "ambiguous", candidates=ids)
    if not matches:
        return _result("برای این نام کد رسمیِ قابل‌تطبیق پیدا نشد؛ نماد مشابه جایگزین نشد.", "not_found")
    code, instrument = next(iter(matches.items()))
    label = str(instrument.get("lVal18AFC") or query)
    issuer = str(instrument.get("lVal30") or "")
    market = str(instrument.get("flowTitle") or "")
    source = f"https://www.tsetmc.com/InstInfo/{code}"
    hist = await client.get_closing_price_daily_list(code, 320)
    flow = await client.get_client_type_history(code) if hist.success else None
    by_day: dict[str, dict[str, Any]] = {}
    duplicate_days: set[str] = set()
    for r in _list(hist, "closingPriceDaily"):
        if not isinstance(r, dict) or str(r.get("insCode")) != code:
            continue
        d = _day(r.get("dEven"))
        if not d or not (_num(r.get("qTotTran5J")) or 0) > 0:
            continue
        row = dict(date=d, source=source, **{
          key: _num(r.get(field)) for key, field in {
            "open":"priceFirst", "high":"priceMax", "low":"priceMin", "close":"pClosing",
            "last":"pDrCotVal", "volume":"qTotTran5J", "turnover":"qTotCap", "previous_close":"priceYesterday",
          }.items()})
        if d in by_day and row != by_day[d]:
            duplicate_days.add(d)
        by_day[d] = row
    if not by_day:
        return _result(f"برای {label} تاریخچهٔ معتبر روزانه از مرجع نرسید؛ بک‌تست و ML اجرا نشد.",
                       "insufficient_history", symbol=label, ins_code=code, source=source)
    keys = sorted(by_day)
    rows: list[dict[str, Any]] = []
    flow_by_day: dict[str, tuple[float | None, float | None]] = {}
    flow_conflict: set[str] = set()
    if flow is not None:
        for record in _list(flow, "clientType"):
            if not isinstance(record, dict) or str(record.get("insCode")) != code:
                continue
            d = _day(record.get("recDate"))
            if d not in by_day:
                continue
            pair = _num(record.get("buy_I_Value")), _num(record.get("sell_I_Value"))
            if d in flow_by_day and flow_by_day[d] != pair:
                flow_conflict.add(d)
            flow_by_day[d] = pair
    for d in keys:
        row = by_day[d]
        if d in flow_by_day and d not in flow_conflict:
            row["buy_retail_value"], row["sell_retail_value"] = flow_by_day[d]
        rows.append(row)
    chart: list[dict[str, Any]] = []
    for row in rows:
        # Keep only the contiguous tail with internally consistent prices.
        if row["date"] in duplicate_days or not row["close"] or not row["previous_close"]:
            chart = []
            continue
        if chart and abs(row["previous_close"] / chart[-1]["close"] - 1) > 0.005:
            chart = []
        chart.append(row)
    consistent = chart or ([rows[-1]] if rows[-1]["date"] not in duplicate_days else [])
    if fund_nav is None and external_nav_enabled:
        fund_nav = await _fetch_fund_nav(code)
    metrics = build_market_summary(consistent, fund_nav=fund_nav)
    bars: list[dict[str, Any]] = []
    for row in chart:
        o, h, lo, last = (row.get(k) for k in ("open", "high", "low", "last"))
        if not (o and h and lo and last and lo <= min(o, last) <= max(o, last) <= h):
            bars = []
            continue
        bars.append(dict(row, close=last))
    bt, ml = await asyncio.to_thread(lambda: (run_baseline_backtest(bars), run_baseline_ml(chart)))
    bt["price_basis"] = "last_trade_ohlc"
    ml = _publication_gate(ml)
    ml["price_basis"] = "official_closing_price"
    latest = metrics.get("latest") or {}
    text = [
        f"{label} | {issuer or market} | کد رسمی: {code}",
        f"جلسه {metrics.get('as_of') or 'نامشخص'} (میلادی)، ارقام تابلو به ریال",
        *metrics.get("narrative_fa", []),
    ]
    if latest.get("low") is not None and latest.get("high") is not None:
        text.append(f"بازهٔ ثبت‌شدهٔ جلسه: {_fmt(latest['low'])} تا {_fmt(latest['high'])} ریال؛ این بازه به‌خودی‌خود حمایت یا مقاومت قطعی نیست.")
    if bt["status"] == "ok":
        text.append(f"بک‌تست نمونه: {bt['trades_count']} معاملهٔ بسته، بازده خالص فرضی {_fmt(bt['realized_net_return_pct'])}٪، خرید و نگهداری {_fmt(bt.get('buy_and_hold_net_return_pct'))}٪. هزینهٔ فرضی هر طرف ۰٫۵٪؛ اجرای واقعی در صف تضمین نشده.")
    else:
        text.append("بک‌تست: نتیجهٔ قابل اتکا برای نمایش به دست نیامد؛ کمبود داده یا نبود معاملهٔ بسته را صفر تلقی نکن.")
    evaluation = ml.get("evaluation") or {}
    model, baseline = evaluation.get("model") or {}, evaluation.get("naive") or {}
    if model.get("accuracy") is not None and baseline.get("accuracy") is not None:
        text.append(f"دقت جهت روی {evaluation.get('test_samples')} نمونهٔ دیده‌نشده: "
                    f"مدل {_fmt(100 * model['accuracy'])}٪، معیار ساده {_fmt(100 * baseline['accuracy'])}٪.")
    forecast = ml.get("forecast")
    if forecast:
        text.append("ML: مدل آزمایشی در ارزیابی خارج از نمونه از معیار ساده بهتر بود. جهت آزمایشی جلسهٔ بعد: "
                    + ("صعودی" if forecast.get("direction") == "up" else "غیرصعودی") + "؛ نه سیگنال قطعی معامله.")
    else:
        text.append("ML: به‌دلیل کمبود داده یا اثبات‌نشدن برتری بر معیار ساده، پیش‌بینی منتشر نشد.")
    if len(bars) != len(chart):
        text.append("بک‌تست فقط از OHLC معتبرِ آخرین معامله استفاده کرد؛ قیمت پایانی رسمی برای مدل ML جداست.")
    if len(chart) < len(rows):
        text.append(f"برای جلوگیری از مخدوش‌شدن آزمون، فقط {len(chart)} جلسه از انتهای تاریخچهٔ سازگار وارد مدل شد.")
    if fund_nav is None and (label.startswith("ص.") or issuer.startswith("ص.") or str(instrument.get("cgrValCot")) == "T1"):
        text.append("NAV تاریخ‌دار و قابل‌تأیید در این پاسخ موجود نبود؛ تخفیف یا حباب محاسبه نشد.")
    from services.codal_symbol_analysis import official_codal_symbol_analysis

    report_day = date.fromisoformat(metrics["as_of"]) if metrics.get("as_of") else None
    codal = await official_codal_symbol_analysis(label, as_of=report_day, ins_code=code)
    text.extend(metrics.get("limitations_fa", []))
    text.append("منبع تابلو، تاریخچه و حقیقی/حقوقی: TSETMC. گزارش، ارزش‌گذاری بنیادی کامل یا توصیهٔ خرید و فروش نیست.")
    return _result("\n\n".join(text), metrics.get("status", "partial"), symbol=label, ins_code=code,
                   source=source, issuer_name=issuer, market=market, metrics=metrics, backtest=bt, ml=ml, codal=codal,
                   tests_coverage={"returned_traded_sessions": len(rows), "consistent_tail": len(chart)})


_ANALYZE = r"(?:تحلیل|آنالیز|انالیز|بررسی|analyse|analyze)"
_SYMBOL = r"(?P<symbol>[\w\u200c][\w\u200c .-]{0,49}?)"
_DEPTH = r"(?:کامل|عمیق|دقیق)"
_ANALYSIS_REQUESTS = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"{_ANALYZE}\s+(?:{_DEPTH}\s+)?(?:(?:نماد|سهم|صندوق)\s+)?{_SYMBOL}(?:\s+{_DEPTH})?(?:\s+(?:کن|بده))?[؟?!\.]*",
    rf"(?:(?:نماد|سهم|صندوق)\s+)?{_SYMBOL}\s+(?:(?:رو|را)\s+)?(?:{_DEPTH}\s+)?{_ANALYZE}(?:\s+(?:کن|بده))?[؟?!\.]*",
))


def explicit_analysis_symbol(text: str) -> str | None:
    text = text.strip().replace("«", "").replace("»", "")
    for pattern in _ANALYSIS_REQUESTS:
        match = pattern.fullmatch(text)
        if match:
            name = match["symbol"].strip()
            if _norm(name) not in {"بازار", "روزانه", "امروز", "هفتگی", "ماهانه", "مقایسه", "نماد", "سهم", "صندوق"} and not re.search(
                    r"\b(?:با|یا|مقایسه|پرتفوی|واچ\s*لیست|و)\b", name):
                return name
    return None
