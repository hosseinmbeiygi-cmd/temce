"""BrsApi History Fetch Service — fetches historical data from Gold_Currency_Pro.php.

The provider call is executed in a worker thread for the legacy synchronous
surface, but the HTTP request itself always goes through ``BrsApiClient`` so
the shared budget, retry policy and post-302 circuit are applied.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from brsapi.client import BrsApiClient
from brsapi.config import BrsApiEndpoints, get_brsapi_settings
from brsapi.quality import daily_bar_issues, normalize_jalali_date
from core.logging import get_logger

logger = get_logger(__name__)

_brsapi_settings = get_brsapi_settings()
API_KEY = _brsapi_settings.api_key

_executor = ThreadPoolExecutor(max_workers=2)

# Gold/coin symbols for table routing
GOLD_SYMBOLS = {
    "IR_GOLD_18K", "IR_GOLD_24K", "IR_GOLD_MELTED",
    "IR_COIN_1G", "IR_COIN_BAHAR", "IR_COIN_EMAMI",
    "IR_COIN_HALF", "IR_COIN_QUARTER",
}
GOLD_SYMBOLS.update({f"IR_PCOIN_{s}" for s in [
    "1-1G", "1-2G", "1-3G", "1-4G", "1-5G",
    "100MG", "1G", "200MG", "300MG", "400MG",
    "500MG", "600MG", "700MG", "800MG", "900MG",
]})


@dataclass
class FetchReport:
    """Outcome of one symbol's history fetch.

    ``record_count`` is the number of bars actually written. ``invalid_count``
    counts provider bars the quality rules rejected (see ``brsapi.quality``) and
    ``failed_count`` counts bars whose INSERT raised — both were previously
    invisible because the insert ran inside ``contextlib.suppress(Exception)``
    (gold/coin/FX and crypto alike) and a rejected bar was simply skipped.
    """

    symbol: str
    section: str
    record_count: int = 0
    invalid_count: int = 0
    failed_count: int = 0
    success: bool = True
    error: str | None = None
    duration_ms: float = 0.0


# ``fetched_at`` (client receive time) is separate from the market date and from
# the DB's ``created_at``. Format matches the other BrsApi varchar(30) stamps.
_FETCH_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


async def _fetch_json(params: dict[str, object]) -> Any:
    """Fetch one provider payload through the shared quota-aware client."""
    client = BrsApiClient(api_key=API_KEY)
    await client.start()
    try:
        result = await client.fetch(BrsApiEndpoints.GOLD_CURRENCY_PRO, params=params)
        if not result.success or result.value is None:
            raise RuntimeError(result.error or "BrsApi history request failed")
        return result.value.data
    finally:
        await client.stop()


def _fetch_json_sync(params: dict[str, object]) -> Any:
    """Run the async shared client from the worker thread."""
    return asyncio.run(_fetch_json(params))


def _fetch_symbol_list_sync(section: str) -> list[str]:
    """Fetch symbol list (sync, called in thread)."""
    data = _fetch_json_sync({"section": section})

    symbols: list[str] = []
    if "gold" in data:
        for sub in ["ounce", "type", "coin", "coin_parsian"]:
            for item in data["gold"].get(sub, []):
                if "symbol" in item:
                    symbols.append(item["symbol"])
    if "currency" in data:
        for sub in ["free", "sana", "nima"]:
            for item in data["currency"].get(sub, []):
                if "symbol" in item:
                    symbols.append(item["symbol"])
    return sorted(set(symbols))


def _fetch_crypto_symbols_sync() -> list[str]:
    """Fetch crypto symbol list (sync, called in thread)."""
    data = _fetch_json_sync({"section": "cryptocurrency"})

    symbols: list[str] = []
    if "cryptocurrency" in data:
        for item in data["cryptocurrency"]:
            if "symbol" in item:
                symbols.append(item["symbol"])
    return sorted(set(symbols))


def _today_jalali() -> str:
    """Current Tehran date as Jalali YYYY-MM-DD — replaces the old hardcoded 1405-05-01 cap."""
    from datetime import datetime

    from brsapi.budget import TEHRAN_TZ
    from brsapi.services.sync_service import _to_jalali_date

    greg = datetime.now(TEHRAN_TZ).strftime("%Y-%m-%d")
    return _to_jalali_date(greg) or greg


def _fetch_history_sync(
    symbol: str,
    date_start: str = "1300-01-01",
    date_end: str | None = None,
) -> list[dict[str, Any]] | None:
    """Fetch history for one symbol (sync, called in thread)."""
    data = _fetch_json_sync({
        "history": 2,
        "symbol": symbol,
        "date_start": date_start,
        "date_end": date_end or _today_jalali(),
    })
    records = data.get("history_daily") or data.get("result")
    if isinstance(records, list):
        return records
    return None


def _num(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("٬", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


class HistoryFetchService:
    """Fetches historical daily data from BrsApi.ir Gold_Currency_Pro endpoint."""

    def __init__(self, session: Any = None) -> None:
        self._session = session

    async def fetch_symbol_list(self, section: str = "gold,currency") -> list[str]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, _fetch_symbol_list_sync, section)

    async def fetch_crypto_symbols(self) -> list[str]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, _fetch_crypto_symbols_sync)

    async def fetch_history(
        self, symbol: str,
        date_start: str = "1300-01-01",
        date_end: str | None = None,
    ) -> list[dict[str, Any]] | None:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            _executor, _fetch_history_sync, symbol, date_start, date_end,
        )

    async def sync_crypto_history(
        self,
        symbols: list[str] | None = None,
        limit: int = 0,
        date_end: str | None = None,
        date_start: str = "1390-01-01",
    ) -> list[FetchReport]:
        from sqlalchemy import text as sql_text

        if symbols is None:
            symbols = await self.fetch_crypto_symbols()
        if limit > 0:
            symbols = symbols[:limit]

        reports: list[FetchReport] = []
        for i, sym in enumerate(symbols):
            t0 = time.monotonic()
            try:
                records = await self.fetch_history(sym, date_start, date_end)
                dur = (time.monotonic() - t0) * 1000

                if not records:
                    reports.append(FetchReport(symbol=sym, section="crypto", duration_ms=dur))
                    continue

                inserted = 0
                existing = 0
                invalid = 0
                failed = 0
                last_error: str | None = None
                fetched_at = datetime.now(UTC).strftime(_FETCH_TIME_FORMAT)
                if self._session:
                    for r in records:
                        # Same market-date rule as gold/coin/FX: the provider's
                        # Jalali trading date, never the ingestion day.
                        trading_date = normalize_jalali_date(r.get("date"))
                        if trading_date is None:
                            invalid += 1
                            logger.warning(
                                "Crypto %s: unparsable source date %r — bar quarantined",
                                sym, r.get("date"),
                            )
                            continue
                        o = _num(r.get("open"))
                        h = _num(r.get("high"))
                        low = _num(r.get("low"))
                        c = _num(r.get("close"))
                        v = _num(r.get("volume"))
                        issues = daily_bar_issues(close=c, high=h, low=low, open=o)
                        if issues:
                            invalid += 1
                            logger.warning(
                                "Crypto %s %s: bar quarantined (%s)",
                                sym, trading_date, ",".join(issues),
                            )
                            continue
                        try:
                            # Audit DB-07: a failed row must not abort the whole
                            # batch on PostgreSQL — wrap each INSERT in its own
                            # SAVEPOINT so the transaction stays usable.
                            #
                            # History is append-only: a re-fetch must not
                            # rewrite a bar that is already stored (audit
                            # stage 8). A provider revision needs an explicit
                            # maintenance action, not a background backfill.
                            async with self._session.begin_nested():
                                result = await self._session.execute(sql_text("""
                                INSERT INTO brsapi_crypto_daily_history
                                    (symbol, date, price_open, price_high, price_low, price_close, volume, fetched_at)
                                VALUES (:sym, :date, :o, :h, :low, :c, :v, :fetched_at)
                                ON CONFLICT (symbol, date) DO NOTHING
                            """), {
                                "sym": sym, "date": trading_date, "o": o, "h": h,
                                "low": low, "c": c, "v": v, "fetched_at": fetched_at,
                            })
                            if result.rowcount:
                                inserted += 1
                            else:
                                existing += 1
                        except Exception as exc:  # noqa: BLE001 — count, never hide
                            failed += 1
                            last_error = f"{type(exc).__name__}: {exc}"
                            logger.warning(
                                "Crypto %s %s: insert failed (%s)",
                                sym, trading_date, last_error,
                            )
                    await self._session.commit()

                reports.append(FetchReport(
                    symbol=sym, section="crypto",
                    record_count=inserted,
                    invalid_count=invalid,
                    failed_count=failed,
                    success=failed == 0,
                    error=last_error,
                    duration_ms=dur,
                ))
                logger.info(
                    "Crypto %s: %d written, %d already stored, %d quarantined, %d failed (%.0fms)",
                    sym, inserted, existing, invalid, failed, dur,
                )

            except Exception as e:
                dur = (time.monotonic() - t0) * 1000
                reports.append(FetchReport(
                    symbol=sym, section="crypto",
                    success=False, error=str(e), duration_ms=dur,
                ))

            if i < len(symbols) - 1:
                import asyncio
                await asyncio.sleep(0.5)

        return reports

    async def sync_gold_currency_history(
        self,
        symbols: list[str] | None = None,
        limit: int = 0,
        date_end: str | None = None,
        date_start: str = "1300-01-01",
    ) -> list[FetchReport]:
        from sqlalchemy import text as sql_text

        if symbols is None:
            symbols = await self.fetch_symbol_list("gold,currency")
        if limit > 0:
            symbols = symbols[:limit]

        reports: list[FetchReport] = []
        for i, sym in enumerate(symbols):
            t0 = time.monotonic()
            try:
                records = await self.fetch_history(sym, date_start, date_end)
                dur = (time.monotonic() - t0) * 1000

                if not records:
                    reports.append(FetchReport(symbol=sym, section="gold_currency", duration_ms=dur))
                    continue

                table = "brsapi_gold_coin_history" if sym in GOLD_SYMBOLS else "brsapi_gold_currency_pro_daily_history"
                inserted = 0
                existing = 0
                invalid = 0
                failed = 0
                last_error: str | None = None
                fetched_at = datetime.now(UTC).strftime(_FETCH_TIME_FORMAT)
                if self._session:
                    for r in records:
                        # Market date, not "today": an unknown date is rejected
                        # rather than stamped with the ingestion day (ISSUE-127).
                        trading_date = normalize_jalali_date(r.get("date"))
                        if trading_date is None:
                            invalid += 1
                            logger.warning(
                                "Gold/Currency %s: unparsable source date %r — bar quarantined",
                                sym, r.get("date"),
                            )
                            continue
                        o = _num(r.get("open"))
                        h = _num(r.get("high"))
                        low = _num(r.get("low"))
                        c = _num(r.get("close"))
                        issues = daily_bar_issues(close=c, high=h, low=low, open=o)
                        if issues:
                            # Quarantine only: the row is not written and the
                            # existing history is never rewritten or deleted.
                            invalid += 1
                            logger.warning(
                                "Gold/Currency %s %s: bar quarantined (%s)",
                                sym, trading_date, ",".join(issues),
                            )
                            continue
                        try:
                            # Audit DB-07: per-row SAVEPOINT (see crypto loop).
                            # Append-only history (stage 8): an existing bar is
                            # kept as stored; re-fetches never rewrite it.
                            async with self._session.begin_nested():
                                result = await self._session.execute(sql_text(f"""
                                INSERT INTO {table}
                                    (symbol, date, price_open, price_high, price_low, price_close, fetched_at)
                                VALUES (:sym, :date, :o, :h, :low, :c, :fetched_at)
                                ON CONFLICT (symbol, date) DO NOTHING
                            """), {
                                "sym": sym, "date": trading_date, "o": o, "h": h,
                                "low": low, "c": c, "fetched_at": fetched_at,
                            })
                            if result.rowcount:
                                inserted += 1
                            else:
                                existing += 1
                        except Exception as exc:  # noqa: BLE001 — count, never hide
                            failed += 1
                            last_error = f"{type(exc).__name__}: {exc}"
                            logger.warning(
                                "Gold/Currency %s %s: insert failed (%s)",
                                sym, trading_date, last_error,
                            )
                    await self._session.commit()

                reports.append(FetchReport(
                    symbol=sym, section="gold_currency",
                    record_count=inserted,
                    invalid_count=invalid,
                    failed_count=failed,
                    success=failed == 0,
                    error=last_error,
                    duration_ms=dur,
                ))
                logger.info(
                    "Gold/Currency %s → %s: %d written, %d already stored, %d quarantined, %d failed (%.0fms)",
                    sym, table, inserted, existing, invalid, failed, dur,
                )

            except Exception as e:
                dur = (time.monotonic() - t0) * 1000
                reports.append(FetchReport(
                    symbol=sym, section="gold_currency",
                    success=False, error=str(e), duration_ms=dur,
                ))

            if i < len(symbols) - 1:
                import asyncio
                await asyncio.sleep(0.5)

        return reports
