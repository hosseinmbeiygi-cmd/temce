"""Output contracts for the market-calculation service.

The service layer maps pandas results into these models; domain code never
imports them. This keeps calculation logic independent of transport concerns
and gives API consumers stable, JSON-safe field names.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SmartMoneySignal = Literal["inflow", "outflow", "neutral", "insufficient_data"]


class MarketCalculationRequest(BaseModel):
    """Request for a symbol's adjusted bars and liquidity/money-flow indicators."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    symbol: str = Field(min_length=1, max_length=50, description="نماد")
    start_date: date | None = Field(default=None, description="شروع بازه (شمسی در لایه API تبدیل می‌شود)")
    end_date: date | None = Field(default=None, description="پایان بازه")
    include_indicators: bool = Field(default=True, description="محاسبه اندیکاتورهای نقدشوندگی/جریان پول")
    strict: bool = Field(default=True, description="خطا در صورت رویداد تعدیل غیرقابل‌دفاع")

    @model_validator(mode="after")
    def _validate_range(self) -> MarketCalculationRequest:
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("start_date must be on or before end_date")
        return self


class AdjustedBar(BaseModel):
    """One raw daily bar and its corporate-action-adjusted counterpart."""

    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float
    value: float | None = None
    trade_count: int | None = None
    price_factor: float = Field(description="ضریب تجمعی قیمت؛ کمتر از ۱ یعنی تعدیل رو به عقب")
    volume_factor: float = Field(description="ضریب تجمعی حجم سهام؛ برای مطالعه اثر افزایش سرمایه")
    open_adj: float
    high_adj: float
    low_adj: float
    close_adj: float
    volume_adj: float


class AppliedCorporateAction(BaseModel):
    """Normalised event plus the one-day factor actually applied to earlier bars."""

    ex_date: date
    action_type: str
    ratio: float = 0.0
    dps: float = 0.0
    price_factor: float
    volume_factor: float


class MarketIndicatorRow(BaseModel):
    """Liquidity, real/legal and smart-money metrics for one trade date."""

    trade_date: date
    close: float
    real_buy_share: float | None = None
    real_sell_share: float | None = None
    real_buy_sell_volume_ratio: float | None = None
    real_buy_sell_value_ratio: float | None = None
    real_buy_per_capita_rial: float | None = None
    real_sell_per_capita_rial: float | None = None
    real_per_capita_ratio: float | None = None
    volume_base_factor: float | None = None
    buyer_power_ratio: float | None = None
    real_net_flow_volume: float | None = None
    real_net_flow_value: float | None = None
    real_net_flow_ratio: float | None = None
    smart_money_pressure: float | None = None
    smart_money_signal: SmartMoneySignal = "insufficient_data"
    mfi: float | None = Field(default=None, description="Money Flow Index در پنجره پیکربندی‌شده")
    cmf: float | None = Field(default=None, description="Chaikin Money Flow در پنجره پیکربندی‌شده")
    relative_volume: float | None = Field(default=None, description="حجم نسبت به میانگین متحرک پنجره")


class MarketCalculationResponse(BaseModel):
    """Complete calculation result: adjusted bars, events and indicator rows."""

    symbol: str
    generated_at: datetime
    start_date: date | None = None
    end_date: date | None = None
    bars: list[AdjustedBar] = Field(default_factory=list)
    indicators: list[MarketIndicatorRow] = Field(default_factory=list)
    corporate_actions: list[AppliedCorporateAction] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
