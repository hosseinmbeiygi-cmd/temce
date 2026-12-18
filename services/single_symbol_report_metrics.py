"""Read-only, evidence-based metrics for a single instrument (IRR)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from math import isfinite
from statistics import mean
from typing import Any


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            try:
                return datetime.fromisoformat(value).date()
            except ValueError:
                return None
    return None


def _number(value: Any, *, allow_zero: bool = True) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(result) or result < 0 or (result == 0 and not allow_zero):
        return None
    return result


def _price(row: Mapping[str, Any], key: str) -> float | None:
    return _number(row.get(key), allow_zero=False)


def _pct(number: float | None, baseline: float | None) -> float | None:
    if number is None or not baseline:
        return None
    return round((number / baseline - 1) * 100, 4)


def _net(row: Mapping[str, Any]) -> float | None:
    buy = _number(row.get("buy_retail_value"))
    sell = _number(row.get("sell_retail_value"))
    return None if buy is None or sell is None else buy - sell


def _fmt(number: float, digits: int = 0) -> str:
    return f"{number:,.{digits}f}".translate(str.maketrans("0123456789,.-", "۰۱۲۳۴۵۶۷۸۹٬٫−"))


def build_market_summary(
    rows: Sequence[Mapping[str, Any]], *, fund_nav: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Summarize dated sessions without filling missing source fields.

    Use ISO Gregorian dates (or date objects). Prices and transaction values
    are in IRR; volume is in shares/units. Windows refer to available sessions,
    never calendar days, and missing observations are explicitly counted.
    """
    limits: list[str] = []
    narrative: list[str] = []
    dated: dict[date, Mapping[str, Any]] = {}
    conflicts: set[date] = set()
    invalid = 0
    for row in rows:
        day = _day(row.get("date"))
        if day is None:
            invalid += 1
        elif day in dated and dated[day] != row:
            conflicts.add(day)
        else:
            dated[day] = row
    if invalid:
        limits.append("رکورد بدون تاریخ معتبر در محاسبه استفاده نشد.")
    if conflicts:
        limits.append("برای برخی تاریخ‌ها دادهٔ متناقض وجود دارد؛ شاخص‌های وابسته به آن اعلام نشد.")
    sessions = sorted(dated)
    if not sessions:
        return {
            "status": "unavailable", "as_of": None, "currency": "IRR",
            "latest": None, "changes_pct": {}, "liquidity": None,
            "retail_flow": None, "nav": None, "levels": None, "source": None,
            "coverage": {"dated_sessions": 0, "conflicting_dates": 0, "invalid_dates": invalid},
            "limitations_fa": limits + ["دادهٔ معاملاتی تاریخ‌دار برای این نماد در دسترس نیست."],
            "narrative_fa": [],
        }

    def get(day: date) -> Mapping[str, Any]:
        return {} if day in conflicts else dated[day]

    as_of = sessions[-1]
    row = get(as_of)
    latest = {key: _price(row, key) for key in ("open", "high", "low", "close", "last")}
    latest["volume"] = _number(row.get("volume"))
    latest["turnover"] = _number(row.get("turnover"))
    if latest["low"] is not None and latest["high"] is not None and latest["low"] > latest["high"]:
        latest["low"] = latest["high"] = None
        limits.append("سقف و کف جلسه با هم سازگار نبودند.")

    prev_close = _price(row, "previous_close")
    if prev_close is None and len(sessions) >= 2:
        prev_close = _price(get(sessions[-2]), "close")
    changes = {
        "close_vs_previous_pct": _pct(latest["close"], prev_close),
        "last_vs_previous_close_pct": _pct(latest["last"], prev_close),
    }
    for window in (5, 20):
        base = _price(get(sessions[-window - 1]), "close") if len(sessions) > window else None
        changes[f"close_{window}_recorded_sessions_pct"] = _pct(latest["close"], base)
    if latest["close"] is not None:
        line = f"پایانی { _fmt(latest['close']) } ریال"
        change = changes["close_vs_previous_pct"]
        if change is not None:
            line += f" ({_fmt(change, 2)}٪ نسبت به پایانی قبلی)"
        if latest["last"] is not None:
            line += f"؛ آخرین معامله {_fmt(latest['last'])} ریال"
        narrative.append(line + ".")
    else:
        limits.append("قیمت پایانی آخرین جلسه در دسترس نیست.")
    if latest["last"] is not None and latest["close"] is not None:
        if changes["last_vs_previous_close_pct"] is not None and changes["last_vs_previous_close_pct"] > 0 and changes["close_vs_previous_pct"] is not None and changes["close_vs_previous_pct"] < 0:
            narrative.append("آخرین معامله مثبت بود، اما قیمت پایانی منفی ماند.")

    previous_days = sessions[-21:-1]
    known_vol = [v for d in previous_days if (v := _number(get(d).get("volume"))) is not None]
    average = mean(known_vol) if len(known_vol) == 20 else None
    volume = latest["volume"]
    ratio = round(volume / average, 4) if volume is not None and average else None
    liquidity = {
        "volume": volume, "turnover_irr": latest["turnover"],
        "previous_20_mean_volume": average, "previous_20_volume_samples": len(known_vol),
        "volume_vs_previous_20_mean": ratio,
    }
    if ratio is not None:
        narrative.append(f"حجم آخرین جلسه {_fmt(ratio, 2)} برابر میانگین ۲۰ جلسهٔ ثبت‌شدهٔ قبلی بود.")
    if average is None:
        limits.append("دادهٔ حجم برای محاسبهٔ میانگین کامل ۲۰ جلسهٔ قبل کافی نیست.")

    today_net = _net(row)
    recent_flows = [net for d in sessions[-5:] if (net := _net(get(d))) is not None]
    five_net = sum(recent_flows) if len(recent_flows) == 5 else None
    retail_flow = {
        "latest_net_irr": today_net, "five_recorded_sessions_net_irr": five_net,
        "five_recorded_sessions_samples": len(recent_flows),
    }
    if today_net is not None:
        flow_label = "خرید" if today_net > 0 else "فروش" if today_net < 0 else "خرید و فروش برابر"
        narrative.append(f"خالص {flow_label} حقیقی در آخرین جلسه: {_fmt(abs(today_net))} ریال.")
    if five_net is not None and today_net is not None and today_net < 0 < five_net:
        narrative.append("فروش خالص آخرین جلسه لزوماً خروج پایدار نیست؛ جمع پنج جلسه هنوز خرید خالص است.")
    if today_net is None:
        limits.append("تفکیک ارزش خرید و فروش حقیقی برای آخرین جلسه کامل نیست.")
    if five_net is None:
        limits.append("جریان پنج‌جلسه‌ای پول حقیقی به‌دلیل نقص داده قابل اعلام نیست.")

    nav: dict[str, Any] | None = None
    if fund_nav is not None:
        nav_date = _day(fund_nav.get("date") or fund_nav.get("as_of"))
        nav_kind = fund_nav.get("kind")
        nav_raw = next((fund_nav[k] for k in ("value", "nav", "unit_nav", "redemption_nav") if fund_nav.get(k) is not None), None)
        value = _number(nav_raw, allow_zero=False)
        same_date = nav_date == as_of and value is not None
        nav = {
            "as_of": nav_date.isoformat() if nav_date else None,
            "value_irr": value, "status": "same_date" if same_date else "not_comparable",
            "kind": nav_kind, "source": fund_nav.get("source"),
            "published_at": fund_nav.get("published_at"),
            "last_vs_nav_pct": _pct(latest["last"], value) if same_date else None,
            "close_vs_nav_pct": _pct(latest["close"], value) if same_date else None,
        }
        premium = nav["last_vs_nav_pct"]
        if not same_date:
            limits.append("NAV تاریخ‌دار و هم‌جلسه در دسترس نیست؛ فاصله از ارزش خالص دارایی اعلام نشد.")
        elif premium is not None:
            direction = "پایین‌تر" if premium < 0 else "بالاتر" if premium > 0 else "برابر"
            narrative.append(f"آخرین معامله نسبت به NAV هم‌تاریخ {_fmt(abs(premium), 2)}٪ {direction} بود.")
            narrative.append("هم‌تاریخ بودن لزوماً به معنی هم‌ساعت بودن تابلو و NAV نیست.")

    return {
        "status": "ok" if latest["close"] is not None else "partial",
        "as_of": as_of.isoformat(), "currency": "IRR", "latest": latest,
        "changes_pct": changes, "liquidity": liquidity, "retail_flow": retail_flow, "nav": nav,
        "levels": {"session_low": latest["low"], "session_high": latest["high"], "kind": "observed_session_range"},
        "source": row.get("source"),
        "coverage": {"dated_sessions": len(sessions), "conflicting_dates": len(conflicts), "invalid_dates": invalid},
        "limitations_fa": limits, "narrative_fa": narrative,
    }
