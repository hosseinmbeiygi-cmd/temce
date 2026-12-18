from __future__ import annotations

import math
import re
from datetime import date, time, timedelta
from typing import Any

import numpy as np

from core.database import AsyncSession
from core.logging import get_logger
from core.result import Result
from core.time.market_dates import parse_market_date
from domain.market_data.quote import Quote
from repositories.instrument_repository import InstrumentRepository
from repositories.quote_repository import QuoteRepository

logger = get_logger(__name__)


class MarketService:
    def __init__(
        self,
        quote_repo: QuoteRepository | None = None,
        instrument_repo: InstrumentRepository | None = None,
        brsapi_query_service: Any | None = None,
        brsapi_client: Any = None,
        session: AsyncSession | None = None,
    ) -> None:
        self.quote_repo = quote_repo or QuoteRepository(session=session)
        self.instrument_repo = instrument_repo or InstrumentRepository(session=session)
        self._brsapi = brsapi_query_service
        self._client = brsapi_client

    async def get_overview(self) -> Result[dict[str, Any]]:
        # Try BrsApi snapshots first (realtime data)
        if self._brsapi:
            try:
                snapshots = await self._brsapi.get_latest_snapshots(limit=500)
                if snapshots:
                    # Compute market stats from snapshots
                    total = len(snapshots)
                    gainers = sum(1 for s in snapshots if (s.get("price_last_change_pct") or 0) > 0)
                    losers = sum(1 for s in snapshots if (s.get("price_last_change_pct") or 0) < 0)
                    total_value = sum(s.get("trade_value") or 0 for s in snapshots)
                    total_volume = sum(s.get("trade_volume") or 0 for s in snapshots)
                    avg_change = sum(s.get("price_last_change_pct") or 0 for s in snapshots) / total if total else 0
                    from core.freshness import newest_fetched_at

                    return Result.ok({
                        "total_instruments": total,
                        "total_quotes": total,
                        "gainers": gainers,
                        "losers": losers,
                        "unchanged": total - gainers - losers,
                        "total_value": total_value,
                        "total_volume": total_volume,
                        "avg_change_pct": round(avg_change, 2),
                        # Source fetch time for the envelope (audit API-04).
                        "data_as_of": newest_fetched_at(snapshots),
                    })
            except Exception:
                logger.exception("Failed to get overview from BrsApi")

        # Fallback to quote repo
        return await self.quote_repo.get_market_summary()

    async def get_index_values(self) -> Result[list[dict[str, Any]]]:
        errors: list[str] = []
        # Try local DB first
        if self._brsapi:
            try:
                indices = await self._brsapi.get_latest_indices()
                if indices:
                    return Result.ok(indices)
            except Exception as exc:
                logger.exception("Failed to fetch index values from BrsApi")
                errors.append(f"brsapi: {exc}")
        # Live fallback: fetch directly from BrsApi API
        if self._client:
            try:
                indices = await self._fetch_live_indices()
                if indices:
                    return Result.ok(indices)
            except Exception as exc:
                logger.exception("Live fetch for indices failed")
                errors.append(f"live: {exc}")
        if errors:
            # A failed source is not an empty market (audit API-02).
            return Result.fail("index values unavailable: " + "; ".join(errors))
        return Result.ok([])

    async def _fetch_live_indices(self) -> list[dict[str, Any]]:
        """Fetch indices directly from BrsApi API when DB is empty."""
        from brsapi.config import BrsApiEndpoints
        from brsapi.parsers import TsetmcParser

        all_indices: list[dict[str, Any]] = []
        failures: list[str] = []
        for idx_type in ("1", "2"):  # TSE, Farabours
            result = await self._client.fetch(
                BrsApiEndpoints.INDEX,
                params={"type": idx_type},
            )
            if result.success and result.value and result.value.data:
                parsed = TsetmcParser.parse_index(result.value.data)
                if isinstance(parsed, list):
                    all_indices.extend(parsed)
            elif not result.success:
                failures.append(f"type={idx_type}: {getattr(result, 'error', None) or 'fetch failed'}")
        if not all_indices and failures:
            raise RuntimeError("; ".join(failures))
        return all_indices

    async def get_top_gainers(self, limit: int = 10) -> Result[list[Quote]]:
        return await self.quote_repo.get_top_gainers(limit)

    async def get_top_losers(self, limit: int = 10) -> Result[list[Quote]]:
        return await self.quote_repo.get_top_losers(limit)

    async def get_most_active(self, limit: int = 10) -> Result[list[Quote]]:
        return await self.quote_repo.get_most_active(limit)

    async def get_sector_summary(self) -> Result[list[dict[str, Any]]]:
        errors: list[str] = []
        if self._brsapi:
            try:
                snapshots = await self._brsapi.get_latest_snapshots(limit=200)
                if snapshots:
                    return Result.ok(self._build_sectors(snapshots))
            except Exception as exc:
                logger.exception("Failed to build sector summary")
                errors.append(f"brsapi: {exc}")
        # Live fallback
        if self._client:
            try:
                snapshots = await self._fetch_live_snapshots()
                if snapshots:
                    return Result.ok(self._build_sectors(snapshots))
            except Exception as exc:
                logger.exception("Live fetch for sector summary failed")
                errors.append(f"live: {exc}")
        if errors:
            return Result.fail("sector summary unavailable: " + "; ".join(errors))
        return Result.ok([])

    @staticmethod
    def _build_sectors(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
        sectors: dict[str, dict[str, Any]] = {}
        for s in snapshots:
            sector = (
                s.get("sector_name")
                or s.get("industry")
                or s.get("sector")
                or "سایر"
            )
            if sector not in sectors:
                sectors[sector] = {"name": sector, "count": 0, "total_value": 0, "avg_change": 0}
            sectors[sector]["count"] += 1
            sectors[sector]["total_value"] += s.get("trade_value", 0) or 0
        for sec in sectors.values():
            # Calculate actual average change from all symbols in this sector
            sector_symbols = [s for s in snapshots if s.get("sector_name") == sec["name"] or s.get("industry") == sec["name"] or s.get("sector") == sec["name"]]
            if sector_symbols:
                avg_change = sum((s.get("price_last_change_pct") or 0) for s in sector_symbols) / len(sector_symbols)
            else:
                avg_change = 0
            sec["avg_change"] = avg_change
        return list(sectors.values())

    async def _fetch_live_snapshots(self) -> list[dict[str, Any]]:
        """Fetch all-symbol snapshots directly from BrsApi API."""
        from brsapi.config import BrsApiEndpoints
        from brsapi.parsers import TsetmcParser

        result = await self._client.fetch(
            BrsApiEndpoints.ALL_SYMBOLS,
            params={"type": "1"},
        )
        if not result.success:
            # Same contract as _fetch_live_indices: a rejected fetch is an error.
            raise RuntimeError(
                f"live snapshots rejected: {getattr(result, 'error', None) or 'unknown error'}"
            )
        if result.value and result.value.data:
            parsed = TsetmcParser.parse_all_symbols(result.value.data)
            if isinstance(parsed, list):
                return parsed
        return []

    async def _get_historical_from_quotes_table(
        self, symbol: str, start_date: str, end_date: str, limit: int = 500
    ) -> list[dict[str, Any]]:
        """
        Fallback: read historical daily data from the core ``quotes`` table
        (QuoteModel / QuoteRepository) when BrsApi tables are empty.

        Resolves the symbol to an instrument_id first, then queries
        QuoteRepository for the matching date range.
        """
        try:
            # 1. Resolve symbol -> instrument_id
            inst_result = await self.instrument_repo.get_by_symbol(symbol)
            if not inst_result.success or not inst_result.value:
                logger.warning("Could not resolve symbol '%s' in instruments table", symbol)
                return []
            instrument_id = inst_result.value.id

            # 2. Query quotes from the core table
            from datetime import date as date_type
            start_dt = date_type.fromisoformat(start_date)
            end_dt = date_type.fromisoformat(end_date)

            quotes_result = await self.quote_repo.get_range(
                instrument_id, start_dt, end_dt, timeframe="1d"
            )
            if not quotes_result.success or not quotes_result.value:
                return []

            # 3. Convert domain Quote objects to plain dicts
            records = []
            for q in quotes_result.value:
                records.append({
                    "date": q.date or "",
                    "symbol": q.symbol or symbol,
                    "price_first": q.price_first or q.price_open or 0,
                    "price_last": q.price_last or q.price_close or 0,
                    "price_close": q.price_close or 0,
                    "price_max": q.price_high or q.price_max or 0,
                    "price_min": q.price_low or q.price_min or 0,
                    "price_yesterday": q.price_yesterday or 0,
                    "price_last_change": q.price_change or 0,
                    "price_last_change_pct": q.price_change_pct or 0,
                    "trade_volume": q.volume or 0,
                    "trade_value": q.value or 0,
                    "trade_count": q.trade_count or 0,
                })
            # Sort descending (newest first), consistent with BrsApiQueryService
            records.sort(key=lambda r: r["date"], reverse=True)
            return records[:limit]
        except Exception:
            logger.exception("Failed to fetch historical data from quotes table for %s", symbol)
            # Callers record this as a source error; an empty list here would
            # be indistinguishable from "no trades in range" (audit API-02).
            raise

    @staticmethod
    def _normalize_history(
        rows: list[dict[str, Any]], start: date, end: date
    ) -> list[dict[str, Any]]:
        # In historical_daily the old Gregorian column can contain fetch dates.
        # Use the raw exchange date. Normalize both calendars before comparing.
        selected: dict[date, dict[str, Any]] = {}
        conflicts: set[date] = set()
        price_fields = (
            "price_first", "price_max", "price_min", "price_close", "price_last",
            "trade_volume", "trade_count", "trade_value",
        )
        for row in rows:
            raw = row.get("date") or row.get("shamsi_date") or row.get("trade_date")
            parsed = parse_market_date(raw)
            if parsed is None or not start <= parsed.gregorian_date <= end:
                continue
            trade_day = parsed.gregorian_date
            previous = selected.get(trade_day)
            source_id = row.get("ins_id") or row.get("instrument_id")
            if previous is not None:
                prior_id = previous.get("ins_id") or previous.get("instrument_id")
                if (source_id and prior_id and source_id != prior_id) or any(
                    previous.get(k) != row.get(k) for k in price_fields
                ):
                    conflicts.add(trade_day)
                continue
            selected[trade_day] = dict(
                row, date=trade_day.isoformat(), gregorian_date=trade_day.isoformat(),
                shamsi_date=parsed.shamsi_date
            )
        return [selected[day] for day in sorted(selected, reverse=True) if day not in conflicts]

    async def _load_brsapi_history_range(self, symbol: str, start: date, end: date):
        if callable(getattr(type(self._brsapi), "get_historical_daily_range", None)):
            return await self._brsapi.get_historical_daily_range(symbol, start, end, limit=500)
        return await self._brsapi.get_historical_daily(symbol, limit=500)

    @staticmethod
    def _history_bounds(start: str, end: str):
        a, b = parse_market_date(start), parse_market_date(end)
        if not a or not b or a.gregorian_date > b.gregorian_date:
            return None
        return a.gregorian_date, b.gregorian_date

    async def get_historical_quotes(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> Result[list[dict[str, Any]]]:
        bounds = self._history_bounds(start_date, end_date)
        if bounds is None:
            return Result.fail("invalid historical date range")
        start, end = bounds
        errors: list[str] = []
        # Try the local BrsApi daily history before any live fallback.
        if self._brsapi:
            try:
                data = await self._load_brsapi_history_range(symbol, start, end)
                filtered = self._normalize_history(data, start, end)
                if filtered:
                    return Result.ok(filtered)
            except Exception as exc:
                logger.exception("Failed to fetch historical quotes from BrsApi DB")
                errors.append(f"brsapi: {exc}")
        # ── Step 2: Try core quotes table (QuoteModel) ──
        try:
            records = await self._get_historical_from_quotes_table(symbol, start.isoformat(), end.isoformat(), limit=500)
            if records:
                return Result.ok(records)
        except Exception as exc:
            logger.exception("Failed to fetch historical quotes from quotes table")
            errors.append(f"quotes table: {exc}")
        # ── Step 3: Live BrsApi API fallback with l18 resolution ──
        if self._client:
            try:
                live_data = await self._fetch_live_history(symbol, limit=500)
                if live_data:
                    filtered = self._normalize_history(live_data, start, end)
                    if filtered:
                        return Result.ok(filtered)
            except Exception as exc:
                logger.exception("Live fetch for historical quotes failed")
                errors.append(f"live: {exc}")
        if errors:
            return Result.fail("historical quotes unavailable: " + "; ".join(errors))
        return Result.ok([])

    async def get_ohlcv(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
        timeframe: str = "1d",
    ) -> Result[list[dict[str, Any]]]:
        bounds = self._history_bounds(start_date, end_date)
        if bounds is None:
            return Result.fail("invalid historical date range")
        start, end = bounds
        errors: list[str] = []
        # Try the local BrsApi daily history before any live fallback.
        if self._brsapi:
            try:
                raw = await self._load_brsapi_history_range(symbol, start, end)
                filtered = self._normalize_history(raw, start, end)
                ohlcv = [self._to_ohlcv(d) for d in filtered]
                if ohlcv:
                    return Result.ok(ohlcv)
            except Exception as exc:
                logger.exception("Failed to fetch OHLCV data from BrsApi DB")
                errors.append(f"brsapi: {exc}")
        # ── Step 2: Try core quotes table (QuoteModel) ──
        try:
            records = await self._get_historical_from_quotes_table(symbol, start.isoformat(), end.isoformat(), limit=500)
            if records:
                ohlcv = [self._to_ohlcv(r) for r in records]
                if ohlcv:
                    return Result.ok(ohlcv)
        except Exception as exc:
            logger.exception("Failed to fetch OHLCV from quotes table")
            errors.append(f"quotes table: {exc}")
        # ── Step 3: Live BrsApi API fallback with l18 resolution ──
        if self._client:
            try:
                live_data = await self._fetch_live_history(symbol, limit=500)
                if live_data:
                    filtered = self._normalize_history(live_data, start, end)
                    ohlcv = [self._to_ohlcv(d) for d in filtered]
                    if ohlcv:
                        return Result.ok(ohlcv)
            except Exception as exc:
                logger.exception("Live fetch for OHLCV failed")
                errors.append(f"live: {exc}")
        if errors:
            return Result.fail("OHLCV unavailable: " + "; ".join(errors))
        return Result.ok([])

    @staticmethod
    def _to_ohlcv(d: dict[str, Any]) -> dict[str, Any]:
        return {
            "date": d.get("date"),
            "open": d.get("price_first"),
            "high": d.get("price_max"),
            "low": d.get("price_min"),
            "close": d.get("price_last"),
            "volume": d.get("trade_volume"),
        }

    async def get_candles(
        self,
        symbol: str,
        candle_type: str = "3",
        limit: int = 300,
    ) -> Result[list[dict[str, Any]]]:
        """Candlestick OHLCV from ``brsapi_candlesticks`` for charting.

        Args:
            symbol: Symbol name (e.g. ``فولاد``).
            candle_type: ``1`` realtime 2-min bars, ``2`` unadjusted daily,
                ``3`` adjusted daily (default).
            limit: Maximum number of bars (newest kept).

        Returns bars oldest-first with a Gregorian ISO date, and a market
        time for intraday bars. Only unadjusted daily requests may fall back
        to generic daily history. Missing typed data is an empty success;
        rejected or unreadable typed data is not.
        """
        if self._brsapi:
            try:
                raw = await self._brsapi.get_candlesticks(
                    symbol, candle_type=candle_type, limit=limit
                )
            except Exception:
                logger.exception("Failed to fetch candlesticks for %s", symbol)
                if candle_type != "2":
                    return Result.fail("Unable to read candles for the requested series")
            else:
                if raw:
                    try:
                        bars = [self._candle_to_ohlcv(c, candle_type) for c in raw]
                    except ValueError:
                        logger.warning("Invalid candlestick series for %s (type %s)", symbol, candle_type)
                        if candle_type != "2":
                            return Result.fail("Invalid candles for the requested series")
                    else:
                        # Preserve the query's newest-first selection for chart display.
                        bars.reverse()
                        return Result.ok(bars)
        if candle_type != "2":
            return Result.ok([])

        # Only the unadjusted chart may use generic daily history.
        end = date.today()
        start = end - timedelta(days=limit * 3)
        return await self.get_ohlcv(symbol, start.isoformat(), end.isoformat())

    @staticmethod
    def _candle_to_ohlcv(c: dict[str, Any], candle_type: str) -> dict[str, Any]:
        """Reject mismatched, missing or invalid chart data rather than filling it."""
        if not isinstance(c, dict) or str(c.get("candle_type")) != candle_type:
            raise ValueError("candle type does not match request")
        market_date = parse_market_date(c.get("gregorian_date") or c.get("date"))
        if market_date is None:
            raise ValueError("invalid market date")

        market_time = c.get("time")
        if candle_type == "1":
            if not isinstance(market_time, str) or not re.fullmatch(
                r"[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?", market_time
            ):
                raise ValueError("intraday candle is missing a valid time")
            parts = [int(part) for part in market_time.split(":")]
            time(*parts)  # Reject values outside the clock's hour/minute/second ranges.

        numbers = {field: c.get(field) for field in ("open", "high", "low", "close", "volume")}
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in numbers.values()
        ):
            raise ValueError("missing or non-finite OHLCV")
        lowest = min(numbers["open"], numbers["close"])
        highest = max(numbers["open"], numbers["close"])
        if not 0 < numbers["low"] <= lowest <= highest <= numbers["high"] or numbers["volume"] < 0:
            raise ValueError("inconsistent OHLCV")

        return {
            "date": market_date.gregorian_date.isoformat(),
            "time": market_time if candle_type == "1" else None,
            "shamsi_date": c.get("shamsi_date"),
            **numbers,
        }

    async def calculate_indicator(
        self,
        symbol: str,
        indicator: str,
        params: dict[str, Any] | None = None,
    ) -> Result[dict[str, Any]]:
        """Compute a technical indicator for a symbol.

        Fetches historical data (DB-first, then live BrsApi API with l18 resolution),
        then computes the requested indicator (sma, ema, rsi, macd, bollinger).

        Returns a dict with ``dates`` and ``values`` where ``values`` is either a
        ``list[float]`` (sma/ema/rsi) or a ``dict[str, list[float]]`` with named
        sub-series (macd: macd/signal/histogram; bollinger: upper/middle/lower).
        """
        params = params or {}
        # ── Step 1: Fetch historical data ──
        raw: list[dict[str, Any]] = []
        if self._brsapi:
            try:
                raw = await self._brsapi.get_historical_daily(symbol, limit=500)
            except Exception:
                logger.exception("DB fetch for indicator failed")
        if not raw and self._client:
            try:
                raw = await self._fetch_live_history(symbol, limit=500)
            except Exception:
                logger.exception("Live fetch for indicator failed")
        if not raw:
            return Result.fail(f"No historical data for {symbol}")
        # ── Step 2: Extract OHLCV arrays (chronological order) ──
        sorted_data = sorted(raw, key=lambda d: d.get("date", ""))
        closes = [d.get("price_last", 0) or 0 for d in sorted_data]
        highs = [d.get("price_max", 0) or d.get("price_first", 0) or 0 for d in sorted_data]
        lows = [d.get("price_min", 0) or d.get("price_first", 0) or 0 for d in sorted_data]
        volumes = [d.get("trade_volume", 0) or 0 for d in sorted_data]
        dates = [d.get("date", "") for d in sorted_data]
        # ── Step 3: Compute indicator ──
        try:
            result = self._compute_indicator(indicator, closes, params, highs, lows, volumes)
            # Align dates: single-line uses list length, multi-line uses first sub-series
            if isinstance(result, list):
                data_len = len(result)
            else:
                first_series = next(iter(result.values()), []) if result else []
                data_len = len(first_series)
            return Result.ok({
                "symbol": symbol,
                "indicator": indicator,
                "params": params,
                "dates": dates[-data_len:] if data_len else dates,
                "values": result,
            })
        except ValueError as e:
            return Result.fail(str(e))

    @staticmethod
    def _compute_indicator(
        indicator: str,
        closes: list[float],
        params: dict[str, Any],
        highs: list[float] | None = None,
        lows: list[float] | None = None,
        volumes: list[float] | None = None,
    ) -> list[float] | dict[str, list[float]]:
        """Compute a technical indicator from price data.

        Returns a ``list[float]`` for single-line indicators or a
        ``dict[str, list[float]]`` for multi-line ones (macd, bollinger,
        stochastic, ichimoku).
        """
        period: int = int(params.get("period", 14))
        if indicator == "sma":
            return MarketService._sma(closes, period)
        if indicator == "ema":
            return MarketService._ema(closes, period)
        if indicator == "rsi":
            return MarketService._rsi(closes, period)
        if indicator == "macd":
            fast = int(params.get("fast", 12))
            slow = int(params.get("slow", 26))
            signal_p = int(params.get("signal", 9))
            macd_line, signal_line, histogram = MarketService._macd(closes, fast, slow, signal_p)
            # Validate that fast < slow for valid MACD calculation
            if fast >= slow:
                raise ValueError("MACD parameter error: fast must be less than slow")
            return {"macd": macd_line, "signal": signal_line, "histogram": histogram}
        if indicator == "bollinger":
            stddev = float(params.get("stddev", 2))
            upper, middle, lower = MarketService._bollinger(closes, period, stddev)
            return {"upper": upper, "middle": middle, "lower": lower}
        if indicator == "stochastic":
            k_smooth = int(params.get("k_smooth", 3))
            d_smooth = int(params.get("d_smooth", 3))
            k_line, d_line = MarketService._stochastic(highs or [], lows or [], closes, period, k_smooth, d_smooth)
            return {"k": k_line, "d": d_line}
        if indicator == "atr":
            return MarketService._atr(highs or [], lows or [], closes, period)
        if indicator == "obv":
            return MarketService._obv(closes, volumes or [])
        if indicator == "williams_r":
            return MarketService._williams_r(highs or [], lows or [], closes, period)
        if indicator == "ichimoku":
            tenkan_p = int(params.get("tenkan", 9))
            kijun_p = int(params.get("kijun", 26))
            senkou_b_p = int(params.get("senkou_b", 52))
            tenkan, kijun, senkou_a, senkou_b, chikou = MarketService._ichimoku(
                highs or [], lows or [], closes, tenkan_p, kijun_p, senkou_b_p,
            )
            # Raw series keep their natural (unequal) warm-up lengths. The API
            # aligns the date axis to the first series; truncating here made
            # tenkan/kijun shorter than their own periods' output and hid the
            # real warm-up from the chart (audit NEW-01).
            return {
                "tenkan": tenkan,
                "kijun": kijun,
                "senkou_a": senkou_a,
                "senkou_b": senkou_b,
                "chikou": chikou,
            }
        raise ValueError(f"Unknown indicator: {indicator}")

    # ── Indicator implementations ───────────────────

    @staticmethod
    def _sma(data: list[float], period: int) -> list[float]:
        if len(data) < period:
            return []
        result = []
        for i in range(period - 1, len(data)):
            result.append(sum(data[i - period + 1:i + 1]) / period)
        return result

    @staticmethod
    def _ema(data: list[float], period: int) -> list[float]:
        if len(data) < period:
            return []
        multiplier = 2 / (period + 1)
        ema = [sum(data[:period]) / period]
        for price in data[period:]:
            ema.append((price - ema[-1]) * multiplier + ema[-1])
        return ema

    @staticmethod
    def _rsi(data: list[float], period: int) -> list[float]:
        if len(data) < period + 1:
            return []
        gains, losses = [], []
        for i in range(1, len(data)):
            delta = data[i] - data[i - 1]
            gains.append(delta if delta > 0 else 0)
            losses.append(-delta if delta < 0 else 0)
        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period
        rsi_vals: list[float] = [100 - (100 / (1 + avg_gain / avg_loss))] if avg_loss != 0 else [100.0]
        for i in range(period, len(gains)):
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period
            if avg_loss == 0:
                rsi_vals.append(100)
            else:
                rsi_vals.append(100 - (100 / (1 + avg_gain / avg_loss)))
        return rsi_vals

    @staticmethod
    def _macd(
        data: list[float], fast: int, slow: int, signal: int
    ) -> tuple[list[float], list[float], list[float]]:
        ema_fast = MarketService._ema(data, fast)
        ema_slow = MarketService._ema(data, slow)
        # Align: both start from the same point
        offset = slow - fast
        macd_line = [ema_fast[i + offset] - ema_slow[i] for i in range(len(ema_slow))]
        signal_line = MarketService._ema(macd_line, signal)
        # Align histogram with signal line
        hist = [macd_line[i] - signal_line[i] for i in range(min(len(macd_line), len(signal_line)))]
        return macd_line, signal_line, hist

    @staticmethod
    def _bollinger(
        data: list[float], period: int, stddev: float
    ) -> tuple[list[float], list[float], list[float]]:
        """Bollinger Bands — numpy vectorised (O(n) via E[X²]−E[X]²)."""
        n = len(data)
        if n < period:
            return [], [], []

        arr = np.asarray(data, dtype=np.float64)
        kernel = np.ones(period, dtype=np.float64) / period

        # Rolling mean (SMA) via convolution
        middle = np.convolve(arr, kernel, mode="valid")

        # Rolling variance: Var(X) = E[X²] − E[X]²
        arr_sq = arr * arr
        mean_sq = np.convolve(arr_sq, kernel, mode="valid")
        variance: Any = mean_sq - middle * middle
        # Clip tiny negative values from floating-point error
        np.maximum(variance, 0.0, out=variance)
        stdev_arr = np.sqrt(variance)

        upper = middle + stddev * stdev_arr
        lower = middle - stddev * stdev_arr

        return upper.tolist(), middle.tolist(), lower.tolist()

    # ── Stochastic %K / %D ────────────────────────────

    @staticmethod
    def _stochastic(
        highs: list[float],
        lows: list[float],
        closes: list[float],
        period: int,
        k_smooth: int = 3,
        d_smooth: int = 3,
    ) -> tuple[list[float], list[float]]:
        """Stochastic Oscillator: returns (raw %K, %D)."""
        n = min(len(highs), len(lows), len(closes))
        if n < period:
            return [], []
        raw_k: list[float] = []
        for i in range(period - 1, n):
            window_high = max(highs[i - period + 1:i + 1])
            window_low = min(lows[i - period + 1:i + 1])
            if window_high == window_low:
                raw_k.append(50.0)
            else:
                raw_k.append(((closes[i] - window_low) / (window_high - window_low)) * 100.0)
        # Smooth %K (SMA of raw %K)
        k_line = MarketService._sma(raw_k, k_smooth)
        # %D = SMA of smoothed %K. It is naturally shorter than %K by
        # (d_smooth - 1); that is the indicator's honest warm-up, not a value
        # to fabricate. The API aligns dates to the first series and the chart
        # renders the missing leading points as gaps (audit NEW-01).
        d_line = MarketService._sma(k_line, d_smooth)
        return k_line, d_line

    # ── ATR (Average True Range) ──────────────────────

    @staticmethod
    def _atr(
        highs: list[float],
        lows: list[float],
        closes: list[float],
        period: int,
    ) -> list[float]:
        """Average True Range — volatility indicator."""
        n = min(len(highs), len(lows), len(closes))
        if n < period + 1:
            return []
        # Compute True Range for each bar
        true_ranges: list[float] = []
        for i in range(1, n):
            tr = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
            true_ranges.append(tr)
        # First ATR = SMA of initial period
        atr = [sum(true_ranges[:period]) / period]
        # Wilder's smoothing for subsequent values
        for i in range(period, len(true_ranges)):
            atr.append((atr[-1] * (period - 1) + true_ranges[i]) / period)
        return atr

    # ── OBV (On-Balance Volume) ───────────────────────

    @staticmethod
    def _obv(closes: list[float], volumes: list[float]) -> list[float]:
        """On-Balance Volume — cumulative volume flow indicator."""
        n = min(len(closes), len(volumes))
        if n == 0:
            return []
        obv = [float(volumes[0])]
        for i in range(1, n):
            if closes[i] > closes[i - 1]:
                obv.append(obv[-1] + volumes[i])
            elif closes[i] < closes[i - 1]:
                obv.append(obv[-1] - volumes[i])
            else:
                obv.append(obv[-1])
        return obv

    # ── Williams %R ───────────────────────────────────

    @staticmethod
    def _williams_r(
        highs: list[float],
        lows: list[float],
        closes: list[float],
        period: int,
    ) -> list[float]:
        """Williams %R — momentum oscillator (inverse of Fast Stochastic)."""
        n = min(len(highs), len(lows), len(closes))
        if n < period:
            return []
        result: list[float] = []
        for i in range(period - 1, n):
            window_high = max(highs[i - period + 1:i + 1])
            window_low = min(lows[i - period + 1:i + 1])
            if window_high == window_low:
                result.append(-50.0)
            else:
                result.append(((window_high - closes[i]) / (window_high - window_low)) * -100.0)
        return result

    # ── Ichimoku Kinko Hyo ────────────────────────────

    @staticmethod
    def _ichimoku(
        highs: list[float],
        lows: list[float],
        closes: list[float],
        tenkan_period: int = 9,
        kijun_period: int = 26,
        senkou_b_period: int = 52,
    ) -> tuple[list[float], list[float], list[float], list[float], list[float]]:
        """Ichimoku Kinko Hyo — returns (tenkan, kijun, senkou_a, senkou_b, chikou)."""
        n = min(len(highs), len(lows), len(closes))
        max_period = max(tenkan_period, kijun_period, senkou_b_period)
        if n < max_period:
            return [], [], [], [], []

        def _mid(period: int) -> list[float]:
            """Tenkan-sen / Kijun-sen style mid-line."""
            out: list[float] = []
            for i in range(period - 1, n):
                hh = max(highs[i - period + 1:i + 1])
                ll = min(lows[i - period + 1:i + 1])
                out.append((hh + ll) / 2.0)
            return out

        tenkan = _mid(tenkan_period)
        kijun = _mid(kijun_period)
        # Align tenkan and kijun to same length (kijun is shorter)
        offset = kijun_period - tenkan_period
        tenkan_aligned = tenkan[offset:]
        min_len = min(len(tenkan_aligned), len(kijun))
        # Senkou Span A = (Tenkan + Kijun) / 2, shifted forward 26 periods
        senkou_a = [(tenkan_aligned[i] + kijun[i]) / 2.0 for i in range(min_len)]
        # Senkou Span B = mid(senkou_b_period), shifted forward 26 periods
        senkou_b = _mid(senkou_b_period)
        # Chikou Span = close shifted backward 26 periods
        chikou = closes[kijun_period:] if n > kijun_period else []
        return tenkan, kijun, senkou_a, senkou_b, chikou

    # ── Live data fetching ────────────────────────────

    async def _fetch_live_history(self, symbol: str, limit: int = 500) -> list[dict[str, Any]]:
        """Fetch historical daily data directly from BrsApi API with l18 resolution."""
        from brsapi.config import BrsApiEndpoints
        from brsapi.parsers import TsetmcParser

        # Resolve symbol to l18 code
        l18: str | None = None
        if self._brsapi:
            try:
                snap = await self._brsapi.get_symbol_snapshot(symbol)
                l18 = snap.get("l18") if snap else None
            except Exception:
                logger.warning("Could not resolve l18 via DB for %s", symbol)
        if not l18 and self._client:
            # Fallback: fetch all symbols to find l18
            try:
                result = await self._client.fetch(
                    BrsApiEndpoints.ALL_SYMBOLS,
                    params={"type": "1"},
                )
                if result.success and result.value and result.value.data:
                    all_sym = TsetmcParser.parse_all_symbols(result.value.data)
                    if isinstance(all_sym, list):
                        for s in all_sym:
                            if s.get("symbol") == symbol or s.get("name") == symbol:
                                l18 = s.get("l18")
                                break
            except Exception:
                logger.exception("Could not resolve l18 via ALL_SYMBOLS for %s", symbol)
        if not l18:
            logger.warning("No l18 code found for symbol %s — cannot fetch live history", symbol)
            return []
        # Fetch history from BrsApi
        result = await self._client.fetch(
            BrsApiEndpoints.HISTORY_PRICE,
            params={"l18": l18, "type": "0"},
        )
        if not result.success:
            # Callers turn this into Result.fail; returning [] here made a
            # rejected fetch look like "no history" (audit API-02).
            raise RuntimeError(
                f"live history rejected for {symbol}: "
                f"{getattr(result, 'error', None) or 'unknown error'}"
            )
        if result.value and result.value.data:
            parsed = TsetmcParser.parse_history_price(result.value.data)
            if isinstance(parsed, list) and parsed:
                # Save to DB for future reads
                try:
                    await self._save_live_history(symbol, parsed)
                except Exception:
                    logger.warning("Failed to persist live history for %s", symbol, exc_info=True)
                return parsed[:limit]
        return []

    async def _save_live_history(self, symbol: str, records: list[dict[str, Any]]) -> None:
        """Persist live-fetched historical records to DB."""
        from brsapi.models.tsetmc import HistoricalDailyModel
        from brsapi.repositories import BulkUpsertRepository
        from core.database import get_session

        async for session in get_session():
            repo = BulkUpsertRepository(session, HistoricalDailyModel)
            await repo.bulk_insert(records)
        # commit() fires after the async for loop completes naturally

    async def get_batch_sparklines(
        self, symbols: list[str], limit: int = 30
    ) -> Result[dict[str, list[float]]]:
        """
        Fetch last N close prices for multiple symbols in a single query.
        Returns {symbol: [close_price_1, close_price_2, ...]} chronological.
        """
        if not symbols:
            return Result.ok({})
        try:
            from core.database import get_session
            from core.database import text as sa_text

            result_map: dict[str, list[float]] = {}
            # Window function: transfer exactly `limit` rows per symbol instead
            # of the full history (which used to stream millions of rows and
            # discard all but the first 30 in Python).
            async for session in get_session():
                placeholders = ", ".join([f":sym{i}" for i in range(len(symbols))])
                params: dict[str, Any] = {f"sym{i}": sym for i, sym in enumerate(symbols)}
                params["lim"] = limit
                sql = sa_text(f"""
                    SELECT symbol, price_close
                    FROM (
                        SELECT q.symbol,
                               q.date,
                               q.price_close,
                               ROW_NUMBER() OVER (
                                   PARTITION BY q.symbol
                                   ORDER BY q.date DESC
                               ) AS rn
                        FROM quotes q
                        WHERE q.symbol IN ({placeholders})
                          AND q.price_close IS NOT NULL
                    ) ranked
                    WHERE rn <= :lim
                    ORDER BY symbol, date DESC
                """)
                rows = await session.execute(sql, params)
                # Group by symbol, in chronological order
                for row in rows:
                    sym = str(row.symbol or "")
                    if not sym:
                        continue
                    if sym not in result_map:
                        result_map[sym] = []
                    result_map[sym].append(float(row.price_close or 0))
            return Result.ok(result_map)
        except Exception as exc:
            logger.exception("Failed to fetch batch sparklines")
            return Result.fail(f"sparklines unavailable: {exc}")

    async def get_market_summary(self) -> Result[dict[str, Any]]:
        return await self.quote_repo.get_market_summary()

    async def get_market_watch(self, limit: int = 500) -> Result[list[dict[str, Any]]]:
        """Newest snapshot quotes, bounded by ``limit``.

        The read is pushed into SQL (newest trade date, ``LIMIT``) instead of
        scanning the whole price table: the unbounded version built 3.4M ORM
        rows per request and never returned within ten minutes.
        """
        quotes_result = await self.quote_repo.get_latest_snapshot(limit)

        if not quotes_result.success:
            return Result.fail(quotes_result.error or "quotes unavailable")
        quotes = quotes_result.unwrap()

        # Batch-resolve market types in ONE query instead of one query per
        # quote (~600 round-trips per request on the market-watch page).
        symbols = [q.symbol for q in quotes if q.symbol]
        market_by_symbol: dict[str, str] = {}
        batch_result = await self.instrument_repo.get_market_types_by_symbols(symbols)
        if batch_result.success and batch_result.value:
            market_by_symbol = batch_result.value

        enriched_quotes: list[dict[str, Any]] = []

        for quote in quotes:
            market = market_by_symbol.get(quote.symbol or "", "Unknown")

            quote_dict = vars(quote).copy()
            quote_dict["market"] = market

            enriched_quotes.append(quote_dict)

        return Result.ok(enriched_quotes)

    async def get_instruments_by_market(self, market_type: str) -> Result[list[Any]]:
        return await self.instrument_repo.get_by_market(market_type)

    async def get_energy_commodity_summary(self) -> Result[dict[str, Any]]:
        if self._brsapi:
            try:
                commodities = await self._brsapi.get_commodity_prices()
                categories = await self._brsapi.get_commodity_categories()
                if commodities:
                    return Result.ok({
                        "summary": {"total_symbols": len(commodities)},
                        "sub_markets": [
                            {"name": cat["category"], "count": cat["count"], "instruments": []}
                            for cat in categories
                        ] if categories else [
                            {"name": "Commodity", "count": len(commodities), "instruments": commodities[:20]},
                            {"name": "Energy", "count": 0, "instruments": []},
                        ],
                    })
            except Exception:
                logger.exception("Failed to fetch commodity data")
        # Live fallback: fetch commodities from BrsApi API
        if self._client:
            try:
                commodities, categories = await self._fetch_live_commodities()
                return Result.ok({
                    "summary": {"total_symbols": len(commodities)},
                    "sub_markets": [
                        {"name": cat["category"], "count": cat["count"], "instruments": []}
                        for cat in categories
                    ] if categories else [
                        {"name": "Commodity", "count": len(commodities), "instruments": commodities[:20]},
                    ],
                })
            except Exception:
                logger.exception("Live fetch for commodities failed")
        return Result.ok({
            "summary": {"total_symbols": 0},
            "sub_markets": [
                {"name": "Commodity", "count": 0, "instruments": []},
                {"name": "Energy", "count": 0, "instruments": []},
            ],
        })

    async def _fetch_live_commodities(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Fetch commodities directly from BrsApi API."""
        from brsapi.config import BrsApiEndpoints
        from brsapi.parsers import CommodityParser

        result = await self._client.fetch(BrsApiEndpoints.COMMODITY)
        if result.success and result.value and result.value.data:
            parsed = CommodityParser.parse(result.value.data)
            if isinstance(parsed, list):
                cats = [{"category": "Commodity", "count": len(parsed)}]
                return parsed, cats
        return [], []

    async def get_macro_data(
        self,
        indicator: str,
        country: str = "iran",
    ) -> Result[dict[str, Any]]:
        if self._brsapi and indicator in ("currency", "dollar", "eur", "gold"):
            try:
                if indicator == "gold":
                    data = await self._brsapi.get_gold_coin_prices()
                else:
                    data = await self._brsapi.get_currency_prices()
                if data:
                    return Result.ok({"indicator": indicator, "country": country, "data": data})
            except Exception:
                logger.exception("Failed to fetch macro data")
        # Live fallback: fetch gold/currency from BrsApi API
        if self._client and indicator in ("currency", "dollar", "eur", "gold"):
            try:
                data = await self._fetch_live_macro(indicator)
                if data:
                    return Result.ok({"indicator": indicator, "country": country, "data": data})
            except Exception:
                logger.exception("Live fetch for macro data failed")
        return Result.ok({"indicator": indicator, "country": country})

    async def _fetch_live_macro(self, indicator: str) -> list[dict[str, Any]]:
        """Fetch macro data directly from BrsApi API using the combined Gold_Currency endpoint.

        The old /Market/Coin.php and /Market/Currency.php endpoints are deprecated (HTTP 404).
        Uses /Market/Gold_Currency.php which returns gold, currency & crypto in one call.
        """
        from brsapi.config import BrsApiEndpoints
        from brsapi.parsers import GoldCurrencyParser

        result = await self._client.fetch(BrsApiEndpoints.GOLD_CURRENCY)
        if not (result.success and result.value and result.value.data):
            return []

        data = result.value.data
        parsed = GoldCurrencyParser.parse_gold(data) if indicator == "gold" else GoldCurrencyParser.parse_currency(data)

        if isinstance(parsed, list):
            return parsed
        return []
