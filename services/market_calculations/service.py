"""Orchestration for adjusted OHLCV and liquidity/money-flow calculations.

Layer boundaries:

* repository → read-only pandas frames (``repositories.market_calculation_repository``)
* domain     → pure adjustment and indicator functions (this package)
* schemas    → JSON-safe Pydantic response models (``schemas.api.market_calculations``)
* service    → this module; it does I/O ordering, slicing and validation only.

The service loads the full price history up to the requested end date before
computing factors. A date-range request is sliced *after* adjustment so a
dividend that occurred before the requested start still has its reference
close and contributes the correct cumulative factor. This keeps backtests and
range queries on the same basis.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from typing import Any, cast

import pandas as pd

from repositories.market_calculation_repository import MarketCalculationRepository
from schemas.api.market_calculations import (
    AdjustedBar,
    AppliedCorporateAction,
    MarketCalculationRequest,
    MarketCalculationResponse,
    MarketIndicatorRow,
    SmartMoneySignal,
)
from services.market_calculations.adjustment import AdjustmentResult, compute_adjusted_ohlcv
from services.market_calculations.indicators import IndicatorConfig, compute_market_indicators


def _as_date(value: Any) -> date:
    return pd.Timestamp(value).date()


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    return int(number) if number is not None else None


def _max_trade_date(bars: pd.DataFrame) -> date:
    dates = pd.to_datetime(bars["date"], errors="coerce").dropna()
    if dates.empty:
        return date.today()
    return dates.max().date()


def _effective_as_of(bars: pd.DataFrame, end_date: date | None) -> date:
    """Last decision date that actually has an observed bar.

    If a caller asks for a window extending past the data, using the requested
    end would admit corporate actions that have no post-event bar.  Those
    actions would then be applied to the whole series, creating look-ahead.
    """
    max_date = _max_trade_date(bars)
    return min(end_date, max_date) if end_date is not None else max_date


def _slice(frame: pd.DataFrame, start_date: date | None, end_date: date | None) -> pd.DataFrame:
    if frame.empty:
        return frame
    dates = pd.to_datetime(frame["date"]).dt.normalize()
    mask = pd.Series(True, index=frame.index)
    if start_date is not None:
        mask &= dates >= pd.Timestamp(start_date)
    if end_date is not None:
        mask &= dates <= pd.Timestamp(end_date)
    return frame.loc[mask].reset_index(drop=True)


def _bar_rows(frame: pd.DataFrame) -> list[AdjustedBar]:
    rows: list[AdjustedBar] = []
    for record in frame.to_dict("records"):
        rows.append(
            AdjustedBar(
                trade_date=_as_date(record["date"]),
                open=float(record["open"]),
                high=float(record["high"]),
                low=float(record["low"]),
                close=float(record["close"]),
                volume=float(record["volume"]),
                value=_as_float(record.get("value")),
                trade_count=_as_int(record.get("trade_count")),
                price_factor=float(record["price_factor"]),
                volume_factor=float(record["volume_factor"]),
                open_adj=float(record["open_adj"]),
                high_adj=float(record["high_adj"]),
                low_adj=float(record["low_adj"]),
                close_adj=float(record["close_adj"]),
                volume_adj=float(record["volume_adj"]),
            )
        )
    return rows


def _indicator_rows(frame: pd.DataFrame, config: IndicatorConfig) -> list[MarketIndicatorRow]:
    mfi_column = f"mfi_{config.mfi_window}"
    cmf_column = f"cmf_{config.cmf_window}"
    relative_column = f"relative_volume_{config.relative_volume_window}"
    rows: list[MarketIndicatorRow] = []
    for record in frame.to_dict("records"):
        rows.append(
            MarketIndicatorRow(
                trade_date=_as_date(record["date"]),
                close=float(record["close"]),
                real_buy_share=_as_float(record.get("real_buy_share")),
                real_sell_share=_as_float(record.get("real_sell_share")),
                real_buy_sell_volume_ratio=_as_float(record.get("real_buy_sell_volume_ratio")),
                real_buy_sell_value_ratio=_as_float(record.get("real_buy_sell_value_ratio")),
                real_buy_per_capita_rial=_as_float(record.get("real_buy_per_capita_rial")),
                real_sell_per_capita_rial=_as_float(record.get("real_sell_per_capita_rial")),
                real_per_capita_ratio=_as_float(record.get("real_per_capita_ratio")),
                volume_base_factor=_as_float(record.get("volume_base_factor")),
                buyer_power_ratio=_as_float(record.get("buyer_power_ratio")),
                real_net_flow_volume=_as_float(record.get("real_net_flow_volume")),
                real_net_flow_value=_as_float(record.get("real_net_flow_value")),
                real_net_flow_ratio=_as_float(record.get("real_net_flow_ratio")),
                smart_money_pressure=_as_float(record.get("smart_money_pressure")),
                smart_money_signal=cast(
                    SmartMoneySignal,
                    str(record.get("smart_money_signal") or "insufficient_data"),
                ),
                mfi=_as_float(record.get(mfi_column)),
                cmf=_as_float(record.get(cmf_column)),
                relative_volume=_as_float(record.get(relative_column)),
            )
        )
    return rows


def _action_rows(frame: pd.DataFrame) -> list[AppliedCorporateAction]:
    rows: list[AppliedCorporateAction] = []
    for record in frame.to_dict("records"):
        rows.append(
            AppliedCorporateAction(
                ex_date=_as_date(record["ex_date"]),
                action_type=str(record["action_type"]),
                ratio=_as_float(record.get("ratio")) or 0.0,
                dps=_as_float(record.get("dps")) or 0.0,
                price_factor=float(record["price_factor"]),
                volume_factor=float(record["volume_factor"]),
            )
        )
    return rows


def _empty_response(
    symbol: str,
    start_date: date | None,
    end_date: date | None,
    warnings: list[str],
    metadata: dict[str, Any],
) -> MarketCalculationResponse:
    return MarketCalculationResponse(
        symbol=symbol,
        generated_at=datetime.now(UTC),
        start_date=start_date,
        end_date=end_date,
        bars=[],
        indicators=[],
        corporate_actions=[],
        warnings=warnings,
        metadata=metadata,
    )


class MarketCalculationService:
    """Application service for adjusted prices plus liquidity/money-flow metrics."""

    def __init__(self, repository: MarketCalculationRepository | None = None) -> None:
        self._repository = repository

    async def calculate(self, request: MarketCalculationRequest) -> MarketCalculationResponse:
        """Load one symbol through the read-only repository and calculate the result."""
        if self._repository is None:
            raise RuntimeError("MarketCalculationService.calculate requires a repository")

        # No start bound here: the adjustment needs every pre-range event and
        # its reference close. The response is sliced after the calculation.
        bars = await self._repository.load_bars(request.symbol, None, request.end_date)
        if bars.empty:
            return _empty_response(
                request.symbol,
                request.start_date,
                request.end_date,
                [f"no OHLCV bars found for {request.symbol}"],
                {"data_source": "repository", "bar_count": 0},
            )

        effective_end = _effective_as_of(bars, request.end_date)
        actions = await self._repository.load_corporate_actions(request.symbol, as_of=effective_end)
        real_legal = None
        if request.include_indicators:
            real_legal = await self._repository.load_real_legal(request.symbol, request.start_date, request.end_date)

        return self.calculate_frames(
            request.symbol,
            bars,
            actions=actions,
            real_legal=real_legal,
            start_date=request.start_date,
            end_date=request.end_date,
            include_indicators=request.include_indicators,
            strict=request.strict,
            data_source="repository",
        )

    def calculate_frames(
        self,
        symbol: str,
        bars: pd.DataFrame,
        *,
        actions: pd.DataFrame | None = None,
        real_legal: pd.DataFrame | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        include_indicators: bool = True,
        strict: bool = True,
        config: IndicatorConfig | None = None,
        data_source: str = "frames",
    ) -> MarketCalculationResponse:
        """Pure-orchestration entry point for callers that already hold frames."""
        settings = config or IndicatorConfig()
        if not symbol or not symbol.strip():
            raise ValueError("symbol must be a non-empty string")

        if bars.empty:
            return _empty_response(
                symbol,
                start_date,
                end_date,
                [f"no OHLCV bars found for {symbol}"],
                {"data_source": data_source, "bar_count": 0, "indicator_windows": _windows(settings)},
            )

        effective_end = _effective_as_of(bars, end_date)
        action_frame = actions if actions is not None and len(actions) else None
        result: AdjustmentResult = compute_adjusted_ohlcv(
            bars,
            action_frame,
            as_of=effective_end,
            strict=strict,
        )
        warnings = list(result.warnings)

        indicator_frame: pd.DataFrame | None = None
        if include_indicators:
            breakdown = real_legal if real_legal is not None and len(real_legal) else None
            if breakdown is None:
                warnings.append("no real/legal breakdown rows; real/legal indicators are null")
            indicator_frame = compute_market_indicators(result.frame, breakdown, settings)

        visible_bars = _slice(result.frame, start_date, end_date)
        visible_indicators = _slice(indicator_frame, start_date, end_date) if indicator_frame is not None else None
        if visible_bars.empty:
            warnings.append("no bars fall inside the requested date range")

        metadata: dict[str, Any] = {
            "data_source": data_source,
            "bar_count": int(len(visible_bars)),
            "adjusted_bar_count": int(len(result.frame)),
            "corporate_action_count": int(len(result.actions)),
            "strict": bool(strict),
            "indicator_windows": _windows(settings),
        }
        return MarketCalculationResponse(
            symbol=symbol,
            generated_at=datetime.now(UTC),
            start_date=start_date,
            end_date=end_date,
            bars=_bar_rows(visible_bars),
            indicators=_indicator_rows(visible_indicators, settings) if visible_indicators is not None else [],
            corporate_actions=_action_rows(result.actions),
            warnings=warnings,
            metadata=metadata,
        )


def _windows(config: IndicatorConfig) -> dict[str, int]:
    return {
        "mfi": config.mfi_window,
        "cmf": config.cmf_window,
        "relative_volume": config.relative_volume_window,
    }
