from __future__ import annotations

from datetime import date
from hashlib import sha1
from math import isfinite
from typing import Any

from core.database import AsyncSession
from core.ids import new_id
from core.logging import get_logger
from core.result import Result
from core.time.market_dates import parse_market_date
from domain.market_data.quote import Quote
from repositories.instrument_repository import InstrumentRepository
from repositories.quote_repository import QuoteRepository
from services.tsetmc_client import TsetmcClient

logger = get_logger(__name__)


class QuoteService:
    def __init__(
        self,
        quote_repo: QuoteRepository | None = None,
        instrument_repo: InstrumentRepository | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        self.quote_repo = quote_repo or QuoteRepository(session=session)
        self.instrument_repo = instrument_repo or InstrumentRepository(session=session)
        self.tsetmc = TsetmcClient()

    # =============================
    # REALTIME INGESTION
    # =============================

    async def ingest_realtime(self, symbol: str, source: str = "tsetmc") -> Result[Quote]:
        """
        Fetch realtime data from TSETMC and save it.
        """

        inst_result = await self.instrument_repo.get_by_symbol(symbol)
        if not inst_result.success:
            return Result.fail(f"Instrument {symbol} not found")

        instrument = inst_result.value

        if instrument is None:
            return Result.fail(f"Instrument {symbol} not found")

        if not instrument.ins_code:
            return Result.fail(f"Instrument {symbol} has no ins_code")

        api_result = await self.tsetmc.get_closing_price_info(instrument.ins_code)
        if not api_result.success:
            return Result.fail(api_result.error or f"TSETMC fetch failed for {symbol}")

        data = api_result.value
        if data is None:
            return Result.fail(f"Empty TSETMC response for {symbol}")

        try:
            quote = Quote(
                id=new_id("quote"),
                instrument_id=instrument.id,
                symbol=symbol,
                price_close=float(data.get("pClosing", 0)),
                price_last=float(data.get("pDrCotVal", 0)),
                price_open=float(data.get("pOpen", 0)),
                price_high=float(data.get("pHigh", 0)),
                price_low=float(data.get("pLow", 0)),
                price_change=float(data.get("priceChange", 0)),
                price_change_pct=float(data.get("priceChangePercent", 0)),
                volume=int(data.get("zTotTran", 0)),
                value=float(data.get("qTotTran5J", 0)),
                trade_count=int(data.get("zTotTran", 0)),
                price_yesterday=float(data.get("priceYesterday", 0)),
                date=str(data.get("dEven", "")),
                time=str(data.get("hEven", "")),
                timeframe="1d",
                data_source=source,
            )

            save_result = await self.quote_repo.save(quote)
            return save_result

        except Exception as e:
            logger.exception("Failed to map TSETMC data")
            return Result.fail(str(e))

    # =============================
    # HISTORICAL PLACEHOLDER
    # =============================

    async def ingest_historical(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> Result[int]:
        """
        Fetch and idempotently persist TSETMC daily closing-price history.

        TSETMC returns ``dEven`` in either Gregorian or Jalali form depending
        on the endpoint/data vintage.  We retain that provider value in
        ``extra`` and store a canonical Gregorian ``date`` plus explicit
        provenance fields.  Rows that cannot be parsed or validated are
        rejected instead of being coerced into a plausible-looking candle.
        """
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except (TypeError, ValueError):
            return Result.fail("Historical dates must be ISO YYYY-MM-DD", code="invalid_date")
        if start > end:
            return Result.fail("start_date must not be after end_date", code="invalid_date_range")

        instrument_result = await self.instrument_repo.get_by_symbol(symbol)
        if not instrument_result.success or instrument_result.value is None:
            return Result.fail(f"Instrument {symbol} not found", code="instrument_not_found")
        instrument = instrument_result.value
        if not str(getattr(instrument, "ins_code", "") or "").strip():
            return Result.fail(
                f"Instrument {symbol} has no ins_code",
                code="instrument_missing_ins_code",
            )

        api_result = await self.tsetmc.get_closing_price_history(instrument.ins_code)
        if not api_result.success:
            return Result.fail(
                api_result.error or f"TSETMC history fetch failed for {symbol}",
                code=api_result.error_code or "provider_error",
            )
        rows = self._history_rows(api_result.value)
        quotes: list[Quote] = []
        for row in rows:
            quote = self._map_historical_row(row, instrument.id, symbol, start, end)
            if quote is not None:
                quotes.append(quote)

        if not quotes:
            return Result.fail(
                f"No valid TSETMC history for {symbol} in requested range",
                code="no_valid_history",
            )

        write_result = await self.quote_repo.bulk_save(
            quotes,
            conflict_target=("symbol", "date", "timeframe"),
            on_conflict="update",
        )
        if not write_result.success or write_result.value is None:
            return Result.fail(
                write_result.error or f"Historical quote write failed for {symbol}",
                code=write_result.error_code or "quote_write_failed",
            )
        return Result.ok(write_result.value.written)

    @staticmethod
    def _history_rows(payload: Any) -> list[dict[str, Any]]:
        """Extract the documented TSETMC closing-price history array."""
        if not isinstance(payload, dict):
            return []
        rows = payload.get("closingPriceHistory")
        if not isinstance(rows, list):
            return []
        return [row for row in rows if isinstance(row, dict)]

    @staticmethod
    def _number(row: dict[str, Any], *keys: str, default: float = 0.0) -> float | None:
        value: Any = default
        for key in keys:
            if key in row and row[key] is not None:
                value = row[key]
                break
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if isfinite(number) and number >= 0 else None

    @classmethod
    def _map_historical_row(
        cls,
        row: dict[str, Any],
        instrument_id: str,
        symbol: str,
        start: date,
        end: date,
    ) -> Quote | None:
        raw_date = row.get("dEven")
        provenance = parse_market_date(str(raw_date) if raw_date is not None else None)
        if provenance is None or not (start <= provenance.gregorian_date <= end):
            return None

        close = cls._number(row, "pClosing")
        last = cls._number(row, "pDrCotVal", default=close or 0.0)
        open_price = cls._number(row, "priceFirst")
        high = cls._number(row, "priceMax")
        low = cls._number(row, "priceMin")
        yesterday = cls._number(row, "priceYesterday")
        volume = cls._number(row, "zTotTran")
        value = cls._number(row, "qTotTran5J")
        if (
            close is None
            or close <= 0
            or last is None
            or open_price is None
            or high is None
            or low is None
            or high < low
            or volume is None
            or value is None
        ):
            return None

        canonical_date = provenance.gregorian_date.isoformat()
        timeframe = "1d"
        stable_key = f"{symbol}|{canonical_date}|{timeframe}".encode()
        quote_id = f"quote_hist_{sha1(stable_key).hexdigest()[:32]}"
        return Quote(
            id=quote_id,
            instrument_id=instrument_id,
            symbol=symbol,
            price_close=close,
            price_open=open_price,
            price_high=high,
            price_low=low,
            price_last=last,
            price_change=cls._number(row, "priceChange") or 0.0,
            price_change_pct=cls._number(row, "priceChangePercent") or 0.0,
            volume=int(volume),
            value=value,
            trade_count=int(volume),
            price_yesterday=yesterday or 0.0,
            price_first=open_price,
            price_max=high,
            price_min=low,
            time=str(row.get("hEven") or ""),
            date=canonical_date,
            gregorian_date=provenance.gregorian_date,
            shamsi_date=provenance.shamsi_date,
            timeframe=timeframe,
            data_source="tsetmc",
            extra={"provider_date": str(raw_date), "provider": "TSETMC"},
        )

    # =============================
    # READ METHODS
    # =============================

    async def get_latest(self, instrument_id: str) -> Result[Quote]:
        return await self.quote_repo.get_latest(instrument_id)

    async def get_history(
        self,
        instrument_id: str,
        start_date: date,
        end_date: date,
        timeframe: str = "1d",
    ) -> Result[list[Quote]]:
        return await self.quote_repo.get_range(
            instrument_id,
            start_date,
            end_date,
            timeframe,
        )

    async def save_quote(self, quote: Quote) -> Result[Quote]:
        return await self.quote_repo.save(quote)

    async def save_quotes(self, quotes: list[Quote]) -> Result[int]:
        count = 0
        for quote in quotes:
            result = await self.quote_repo.save(quote)
            if result.success:
                count += 1
        return Result.ok(count)

    async def create(self, instrument_id: str, **fields: Any) -> Result[Quote]:
        """Build a quote from a JSON body and persist it.

        Used by ``POST /quotes/{instrument_id}``: the payload keys are quote
        fields, so unknown keys are rejected explicitly instead of blowing up
        inside ``Quote.__init__`` with a ``TypeError``.
        """
        allowed = {
            "symbol", "price_close", "price_open", "price_high", "price_low",
            "price_last", "price_change", "price_change_pct", "volume", "value",
            "trade_count", "price_yesterday", "price_first", "price_max",
            "price_min", "ask_price", "ask_volume", "bid_price", "bid_volume",
            "market_status", "time", "date", "timeframe", "data_source", "extra",
        }
        unknown = sorted(set(fields) - allowed)
        if unknown:
            return Result.fail(f"Unknown quote field(s): {', '.join(unknown)}")
        try:
            quote = Quote(id=new_id("quote"), instrument_id=instrument_id, **fields)
        except (TypeError, ValueError) as exc:
            return Result.fail(f"Invalid quote payload: {exc}")
        return await self.quote_repo.save(quote)

    async def get_market_summary(self) -> Result[dict[str, Any]]:
        return await self.quote_repo.get_market_summary()
