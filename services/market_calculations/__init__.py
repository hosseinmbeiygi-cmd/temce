"""Pure market-calculation core plus an optional DB orchestration service.

Importing :mod:`services.market_calculations.adjustment` or
:mod:`services.market_calculations.indicators` does not import SQLAlchemy or
any repository. :class:`MarketCalculationService` is resolved lazily so a
backtest that only needs the pure functions pays no database import cost.
"""

from __future__ import annotations

from typing import Any

from services.market_calculations.adjustment import (
    AdjustmentResult,
    InvalidCorporateActionError,
    InvalidOHLCVError,
    MarketCalculationError,
    compute_adjusted_ohlcv,
    cumulative_price_factors,
)
from services.market_calculations.indicators import IndicatorConfig, compute_market_indicators

__all__ = [
    "AdjustmentResult",
    "IndicatorConfig",
    "InvalidCorporateActionError",
    "InvalidOHLCVError",
    "MarketCalculationError",
    "MarketCalculationService",
    "compute_adjusted_ohlcv",
    "compute_market_indicators",
    "cumulative_price_factors",
]


def __getattr__(name: str) -> Any:
    if name == "MarketCalculationService":
        from services.market_calculations.service import MarketCalculationService

        globals()[name] = MarketCalculationService
        return MarketCalculationService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
