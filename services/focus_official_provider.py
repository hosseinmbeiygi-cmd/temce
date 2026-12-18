"""Bounded, read-only daily history for selected alert instruments."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from core.time.market_dates import parse_market_date

BASE = "https://cdn.tsetmc.com/api"
ID = re.compile(r"[1-9][0-9]{0,18}\Z", re.ASCII)
MAX_RESPONSE = 524_288
LOOKBACK_ROWS = 60
MIN_INTERVAL_SECONDS = 2.5
DEFAULT_COOLDOWN_SECONDS = 900.0
TR = str.maketrans("\u064a\u0643", "\u06cc\u06a9")


class FocusProviderError(ValueError):
    """A redacted, subscriber-safe provider outcome."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _name(value: str) -> str:
    return " ".join(value.translate(TR).split())


def _market_date(value: Any) -> tuple[date, str]:
    item = parse_market_date(str(value or ""))
    if item is None:
        raise FocusProviderError("invalid_market_date")
    return item.gregorian_date, item.shamsi_date


def _decimal(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, Decimal, int, float)):
        raise FocusProviderError("invalid_numeric_value")
    try:
        raw = str(value)
        if len(raw) > 48:
            raise FocusProviderError("invalid_numeric_value")
        result = Decimal(raw)
        if not result.is_finite() or result < 0 or result >= Decimal(10) ** 24:
            raise FocusProviderError("invalid_numeric_value")
        return result
    except DecimalException as exc:
        raise FocusProviderError("invalid_numeric_value") from exc


def _integer(value: Any, ceiling: int) -> int:
    number = _decimal(value)
    if number >= ceiling or number != number.to_integral_value():
        raise FocusProviderError("invalid_integer")
    return int(number)


def _time(value: Any) -> str:
    text = str(value or "0").strip()
    if re.fullmatch(r"\d{1,6}", text, re.ASCII):
        text = text.zfill(6)
        text = f"{text[:2]}:{text[2:4]}:{text[4:]}"
    try:
        return datetime.strptime(text, "%H:%M:%S").strftime("%H:%M:%S")
    except ValueError as exc:
        raise FocusProviderError("invalid_market_time") from exc


@dataclass(frozen=True, slots=True)
class FocusDailyBar:
    ins_code: str
    symbol: str
    trade_date: date
    shamsi_date: str
    time: str
    price_first: Decimal
    price_min: Decimal
    price_max: Decimal
    price_close: Decimal
    price_last: Decimal
    price_yesterday: Decimal
    trade_count: int
    trade_volume: int
    trade_value: Decimal

    def history_values(self) -> dict[str, Any]:
        """Values for the shared unadjusted daily history table."""
        previous = self.price_yesterday
        last_change = self.price_last - previous
        closing_change = self.price_close - previous
        return {
            "ins_id": self.ins_code,
            "instrument_id": self.ins_code,
            "symbol": self.symbol,
            "date": self.shamsi_date,
            "shamsi_date": self.shamsi_date,
            "gregorian_date": self.trade_date,
            "time": self.time,
            "price_first": self.price_first,
            "price_min": self.price_min,
            "price_max": self.price_max,
            "price_close": self.price_close,
            "price_last": self.price_last,
            "price_yesterday": previous,
            "trade_count": self.trade_count,
            "trade_volume": self.trade_volume,
            "trade_value": self.trade_value,
            "price_last_change": last_change if previous else None,
            "price_close_change": closing_change if previous else None,
            "price_last_change_pct": (100 * last_change / previous) if previous else None,
            "price_close_change_pct": (100 * closing_change / previous) if previous else None,
        }


@dataclass(frozen=True, slots=True)
class FocusDailyBatch:
    provider: str
    bars: tuple[FocusDailyBar, ...]
    latest_session: date
    primary_failure: str | None = None


@dataclass(frozen=True, slots=True)
class FocusQuote:
    bar: FocusDailyBar
    observed_at: datetime

    @property
    def provider(self) -> str:
        return "tsetmc"

    @property
    def ins_code(self) -> str:
        return self.bar.ins_code

    @property
    def symbol(self) -> str:
        return self.bar.symbol

    @property
    def observed_on(self) -> date:
        return self.bar.trade_date

    @property
    def last_price(self) -> Decimal:
        return self.bar.price_last

    @property
    def closing_price(self) -> Decimal:
        return self.bar.price_close

    def snapshot_values(self) -> dict[str, Any]:
        values = self.bar.history_values()
        for key in ("date", "shamsi_date", "gregorian_date"):
            del values[key]
        values["fetched_at"] = self.observed_at.astimezone(UTC)
        values["raw_json"] = json.dumps(
            {
                "temce_provider": self.provider,
                "insCode": self.ins_code,
                "trade_date": self.observed_on.isoformat(),
                "source_event_at": self.observed_at.isoformat(),
            }
        )
        return values


def _normalise_quote(
    payload: Any,
    ins_code: str,
    symbol: str,
    now: datetime,
    expected_session: date | None,
    max_age_seconds: int | None,
) -> FocusQuote:
    if not isinstance(payload, dict):
        raise FocusProviderError("invalid_quote")
    row = payload.get("closingPriceInfo", payload)
    if not isinstance(row, dict):
        raise FocusProviderError("invalid_quote")
    claimed_id = row.get("insCode")
    if not isinstance(claimed_id, (str, int)) or str(claimed_id) != ins_code:
        raise FocusProviderError("provider_identity_mismatch")
    for k in ("l18", "symbol"):
        if k in row and (not isinstance(row[k], str) or _name(row[k]) != _name(symbol)):
            raise FocusProviderError("provider_identity_mismatch")
    stamp, shamsi = _market_date(row.get("dEven"))
    market_time = _time(row.get("hEven"))
    if market_time == "00:00:00":
        raise FocusProviderError("quote_missing_exchange_time")
    observed = datetime.fromisoformat(f"{stamp.isoformat()}T{market_time}").replace(tzinfo=ZoneInfo("Asia/Tehran"))
    age = (now.astimezone(UTC) - observed.astimezone(UTC)).total_seconds()
    if (
        age < 0
        or (expected_session is not None and stamp != expected_session)
        or (max_age_seconds is not None and age > max_age_seconds)
    ):
        raise FocusProviderError("quote_stale_or_future")
    count = _integer(row.get("zTotTran"), 2**31)
    volume = _integer(row.get("qTotTran5J"), 2**63)
    value = _decimal(row.get("qTotCap"))
    if not count or not volume or not value:
        raise FocusProviderError("quote_no_verified_trade")
    first = _decimal(row.get("priceFirst", row.get("pOpen")))
    low = _decimal(row.get("priceMin", row.get("pLow")))
    high = _decimal(row.get("priceMax", row.get("pHigh")))
    close, last, prev = (_decimal(row.get(k)) for k in ("pClosing", "pDrCotVal", "priceYesterday"))
    if not 0 < low <= min(first, last) <= max(first, last) <= high or close <= 0:
        raise FocusProviderError("inconsistent_quote_prices")
    return FocusQuote(
        FocusDailyBar(
            ins_code,
            symbol,
            stamp,
            shamsi,
            market_time,
            first,
            low,
            high,
            close,
            last,
            prev,
            count,
            volume,
            value,
        ),
        observed,
    )


Backup = Callable[[str, str], Awaitable[Any]]
Transport = Callable[[str], Awaitable[Any]]


def brsapi_daily_fallback(client: Any) -> Backup:
    """Use the existing quota-governed client, without calling a sync writer."""

    async def fetch(ins_code: str, symbol: str) -> Any:
        from brsapi.config import BrsApiEndpoints

        result = await client.fetch(BrsApiEndpoints.HISTORY_PRICE, params={"l18": symbol, "type": "0"})
        if not result.success or result.value is None:
            raise FocusProviderError("backup_unavailable")
        return result.value.data

    return fetch


def _normalise(
    payload: Any,
    provider: str,
    ins_code: str,
    symbol: str,
    since: date,
    as_of: date,
    expected_session: date | None,
) -> FocusDailyBatch:
    primary = provider == "tsetmc"
    records = payload.get("closingPriceDaily") if primary and isinstance(payload, dict) else payload
    if not isinstance(records, list) or not records or len(records) > (LOOKBACK_ROWS if primary else 18000):
        raise FocusProviderError("empty_or_invalid_daily_series")
    dates: set[date] = set()
    bars: list[FocusDailyBar] = []
    latest: date | None = None
    for row in records:
        if not isinstance(row, dict):
            raise FocusProviderError("invalid_daily_row")
        if primary:
            claimed_id = row.get("insCode")
            if not isinstance(claimed_id, (str, int)) or str(claimed_id) != ins_code:
                raise FocusProviderError("provider_identity_mismatch")
        else:
            # The request is scoped to the already-verified canonical symbol.
            # Reject explicit contradictions; History.php does not always echo IDs.
            for k in ("insCode", "ins_id", "insId"):
                if k in row and str(row[k]) != ins_code:
                    raise FocusProviderError("provider_identity_mismatch")
        for k in ("l18", "symbol"):
            if k in row and (not isinstance(row[k], str) or _name(row[k]) != _name(symbol)):
                raise FocusProviderError("provider_identity_mismatch")
        stamp, shamsi = _market_date(row.get("dEven" if primary else "date"))
        if stamp in dates:
            raise FocusProviderError("duplicate_daily_session")
        dates.add(stamp)
        if stamp > as_of:
            # A live same-day session may appear in daily history. Leave it
            # out until the caller's exchange calendar says it is finalized.
            continue
        if latest is None or stamp > latest:
            latest = stamp
        if stamp < since:
            continue
        count = _integer(row.get("zTotTran" if primary else "tno"), 2**31)
        volume = _integer(row.get("qTotTran5J" if primary else "tvol"), 2**63)
        value = _decimal(row.get("qTotCap" if primary else "tval"))
        if not (count or volume or value):
            continue
        if not count or not volume or not value:
            raise FocusProviderError("inconsistent_trade_totals")
        names = (
            ("priceFirst", "priceMin", "priceMax", "pClosing", "pDrCotVal", "priceYesterday")
            if primary
            else ("pf", "pmin", "pmax", "pc", "pl", "py")
        )
        first, low, high, close, last, previous = (_decimal(row.get(key)) for key in names)
        if not 0 < low <= min(first, last) <= max(first, last) <= high or close <= 0:
            raise FocusProviderError("inconsistent_daily_prices")
        bars.append(
            FocusDailyBar(
                ins_code,
                symbol,
                stamp,
                shamsi,
                _time(row.get("hEven" if primary else "time")),
                first,
                low,
                high,
                close,
                last,
                previous,
                count,
                volume,
                value,
            )
        )
    if latest is None or latest < since or (expected_session is not None and expected_session not in dates):
        raise FocusProviderError("provider_history_stale")
    if not bars:
        raise FocusProviderError("no_verified_traded_sessions")
    # A no-trade placeholder can describe a suspended session; it cannot
    # establish that older completed bars are current. Report a verified traded
    # session only, including when the response is from the backup provider.
    traded = tuple(sorted(bars, key=lambda item: item.trade_date))
    if expected_session is not None and not any(bar.trade_date == expected_session for bar in traded):
        raise FocusProviderError("provider_history_stale")
    return FocusDailyBatch(provider, traded, traded[-1].trade_date)


class FocusOfficialProvider:
    """Official first, with per-process pacing and fail-closed source cooldown."""

    def __init__(self, *, transport: Transport | None = None, fallback: Backup | None = None):
        self._transport = transport or self._fetch
        self._fallback = fallback
        self._gate = asyncio.Lock()
        self._last_request: float | None = None
        self._blocked_until = 0.0
        self._failures = 0

    async def _fetch(self, path: str) -> Any:
        try:
            async with (
                httpx.AsyncClient(timeout=httpx.Timeout(5.0), follow_redirects=False) as client,
                client.stream("GET", BASE + path, headers={"Accept": "application/json"}) as response,
            ):
                status = response.status_code
                if status == 429:
                    wait = DEFAULT_COOLDOWN_SECONDS
                    retry = response.headers.get("Retry-After")
                    if retry:
                        try:
                            wait = max(wait, int(retry))
                        except ValueError:
                            try:
                                when = parsedate_to_datetime(retry)
                                wait = max(wait, (when - datetime.now(UTC)).total_seconds())
                            except (TypeError, ValueError, OverflowError):
                                pass
                    self._blocked_until = max(self._blocked_until, time.monotonic() + wait)
                    raise FocusProviderError("official_rate_limited")
                if status in (401, 403) or 300 <= status < 400:
                    self._blocked_until = max(self._blocked_until, time.monotonic() + 3600)
                    raise FocusProviderError("official_access_blocked")
                if status != 200:
                    raise FocusProviderError("official_http_error")
                if "application/json" not in response.headers.get("Content-Type", "").lower():
                    self._blocked_until = max(self._blocked_until, time.monotonic() + 3600)
                    raise FocusProviderError("official_not_json")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_RESPONSE:
                        raise FocusProviderError("official_response_too_large")
                    body.extend(chunk)
        except httpx.HTTPError as exc:
            raise FocusProviderError("official_connection_failed") from exc
        try:
            return json.loads(body, parse_float=Decimal)
        except (ValueError, RecursionError) as exc:
            raise FocusProviderError("official_invalid_json") from exc

    async def _official(self, path: str) -> Any:
        async with self._gate:
            if time.monotonic() < self._blocked_until:
                raise FocusProviderError("official_cooldown")
            if self._last_request is not None:
                await asyncio.sleep(max(0.0, MIN_INTERVAL_SECONDS - (time.monotonic() - self._last_request)))
            self._last_request = time.monotonic()
            try:
                async with asyncio.timeout(7.0):
                    data = await self._transport(path)
            except TimeoutError as exc:
                self._failure()
                raise FocusProviderError("official_connection_timeout") from exc
            except FocusProviderError:
                self._failure()
                raise
            self._failures = 0
            return data

    def _failure(self) -> None:
        self._failures += 1
        if self._failures >= 3:
            self._blocked_until = max(self._blocked_until, time.monotonic() + DEFAULT_COOLDOWN_SECONDS)
            self._failures = 0

    async def quote(
        self,
        ins_code: str,
        symbol: str,
        *,
        now: datetime,
        expected_session: date | None = None,
        max_age_seconds: int | None = None,
    ) -> FocusQuote:
        if not isinstance(ins_code, str) or not ID.fullmatch(ins_code) or not symbol.strip():
            raise FocusProviderError("invalid_canonical_identity")
        if now.tzinfo is None or now.utcoffset() is None:
            raise FocusProviderError("quote_time_zone_required")
        raw = await self._official(f"/ClosingPrice/GetClosingPriceInfo/{ins_code}")
        return _normalise_quote(raw, ins_code, symbol, now, expected_session, max_age_seconds)

    async def daily(
        self,
        ins_code: str,
        symbol: str,
        since: date,
        as_of: date,
        expected_session: date | None = None,
        *,
        backup: Backup | None = None,
    ) -> FocusDailyBatch:
        if not isinstance(ins_code, str) or not ID.fullmatch(ins_code) or not symbol.strip():
            raise FocusProviderError("invalid_canonical_identity")
        if since > as_of or (expected_session is not None and not since <= expected_session <= as_of):
            raise FocusProviderError("invalid_session_window")
        try:
            payload = await self._official(f"/ClosingPrice/GetClosingPriceDailyList/{ins_code}/{LOOKBACK_ROWS}")
            return _normalise(payload, "tsetmc", ins_code, symbol, since, as_of, expected_session)
        except FocusProviderError as primary_issue:
            fallback = backup or self._fallback
            if fallback is None:
                raise
            payload = await fallback(ins_code, symbol)
            batch = _normalise(payload, "brsapi", ins_code, symbol, since, as_of, expected_session)
            return FocusDailyBatch(batch.provider, batch.bars, batch.latest_session, primary_issue.code)


shared_focus_provider = FocusOfficialProvider()
