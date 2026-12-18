"""Gold Module — Iranian gold market API.

نقاط ورود:
  GET  /gold/live-prices                    قیمت لحظه‌ای (BrsApi)
  POST /gold/coin-bubble                    محاسبه حباب/تخفیف سکه
  GET  /gold/etf-nav-premium                جدول NAV Premium صندوق‌ها
  GET  /gold/arbitrage                      اسکنر آربیتراژ ETF ↔ فیزیکی
  POST /gold/futures/margin-calculator      محاسبه مارجین + لیکوئید (10x IME)
  GET  /gold/futures/positions              لیست پوزیشن‌های باز
  POST /gold/futures/positions              ثبت پوزیشن جدید
  POST /gold/futures/positions/{id}/close   بستن پوزیشن
  GET  /gold/futures/health                 سلامت کل پورتفولیو آتی
  GET  /gold/kill-switch                    وضعیت ACTIVE/WARNING/NORMAL
  GET  /gold/ime/futures                    لیست قراردادهای آتی IME
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import (
    get_alpha_vantage_provider,
    get_brsapi_query_service,
    get_current_user,
    get_domestic_fx_provider,
    get_domestic_gold_provider,
    get_finnhub_earnings_provider,
    get_finnhub_provider,
    get_fmp_provider,
    get_forex_factory_provider,
    get_global_gold_provider,
    get_gold_live_service,
    get_gold_news_rss_provider,
    get_gold_position_service,
)
from core.database import get_session
from core.logging import get_logger
from schemas.api.gold import (
    CoinBubbleRequest,
    CoinBubbleResponse,
    ETFNavPremiumResponse,
    ETFNavPremiumRow,
    FuturesHealthResponse,
    FuturesMarginRequest,
    FuturesMarginResponse,
    FuturesPosition,
    GoldKillSwitchStatus,
    GoldLivePrices,
    GoldLivePricesRequest,
)
from schemas.api.gold.etf import ETF_UNIVERSE
from schemas.common.responses import ApiResponse
from services.gold import (
    FuturesRiskCalculator,
    GoldFuturesPositionService,
    GoldLiveService,
    calculate_coin_bubble,
    evaluate_kill_switch,
)

logger = get_logger(__name__)

router = APIRouter()

# ── 1. Live Prices ────────────────────────────────────────────


@router.get(
    "/live-prices",
    summary="قیمت لحظه‌ای طلا، سکه و دلار",
    response_model=ApiResponse[GoldLivePrices],
)
async def get_live_prices(
    refresh: bool = Query(False, description="اجبار به بازخوانی از BrsApi"),
    service: GoldLiveService = Depends(get_gold_live_service),
) -> ApiResponse[GoldLivePrices]:
    data = await service.get_live_prices(force_refresh=refresh)
    return ApiResponse[GoldLivePrices](success=True, data=GoldLivePrices(**data))


@router.post(
    "/live-prices",
    summary="همانند GET اما با body برای سازگاری با فرانت",
    response_model=ApiResponse[GoldLivePrices],
)
async def post_live_prices(
    body: GoldLivePricesRequest = Body(default_factory=GoldLivePricesRequest),
    service: GoldLiveService = Depends(get_gold_live_service),
) -> ApiResponse[GoldLivePrices]:
    data = await service.get_live_prices(force_refresh=body.refresh)
    return ApiResponse[GoldLivePrices](success=True, data=GoldLivePrices(**data))


# ── 2. Coin Bubble ─────────────────────────────────────────────


@router.post(
    "/coin-bubble",
    summary="محاسبه حباب/تخفیف سکه بهار آزادی",
    response_model=ApiResponse[CoinBubbleResponse],
)
async def post_coin_bubble(body: CoinBubbleRequest) -> ApiResponse[CoinBubbleResponse]:
    try:
        result = calculate_coin_bubble(
            coin_price_irr=body.coin_price_irr,
            gold_oz_usd=body.gold_oz_usd,
            usd_irr=body.usd_irr,
            weight_g=body.weight_g,
            purity=body.purity,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ApiResponse[CoinBubbleResponse](
        success=True,
        data=CoinBubbleResponse(
            coin_intrinsic_irr=result.coin_intrinsic_irr,
            coin_market_irr=result.coin_market_irr,
            bubble_pct=result.bubble_pct,
            signal=result.signal,
            reason=result.reason,
            inputs=body,
        ),
    )


# ── 3. ETF NAV Premium ─────────────────────────────────────────


@router.get(
    "/etf-nav-premium",
    summary="جدول NAV Premium/Discount صندوق‌های طلا",
    response_model=ApiResponse[ETFNavPremiumResponse],
)
async def get_etf_nav_premium(
    service: GoldLiveService = Depends(get_gold_live_service),
) -> ApiResponse[ETFNavPremiumResponse]:
    """NAV ذاتی از انس و دلار محاسبه می‌شود؛ پرمیوم فقط وقتی اعلام می‌شود که قیمت
    معاملاتی واقعی آن صندوق در دسترس باشد (وگرنه NO_DATA برمی‌گردد، نه عدد نمونه)."""
    from core.time import utc_now_iso

    live = await service.get_live_prices()
    oz_usd = float(live.get("gold_oz_usd") or 0)
    usd_irr = float(live.get("usd_irr") or 0)

    items: list[ETFNavPremiumRow] = []

    for symbol, info in ETF_UNIVERSE.items():  # type: ignore[var-annotated]
        # NAV ذاتی هر واحد (فرض: هر واحد ≈ ۰.۱ گرم طلای ۱۸ عیار) — برآورد، نه دادهٔ صندوق
        # formula: (USD/g24k) × 0.1g × 0.750 purity × (Toman/USD) → Toman per unit
        nav = (oz_usd / 31.1035) * 0.1 * 0.750 * usd_irr if oz_usd and usd_irr else 0.0

        # No real traded price is wired for these tickers yet. It used to be synthesized as
        # nav * 1.005, which made every gold ETF report a +0.5% premium forever.
        row = ETFNavPremiumRow(
            symbol=symbol,
            name_fa=info["name_fa"],
            isin=info["isin"],
            market_price=None,
            nav=round(nav, 0) if nav else None,
            premium_pct=None,
            signal="NO_DATA",
            reason="قیمت معاملاتی این صندوق به دادهٔ بازار متصل نیست؛ پرمیوم اندازه‌گیری نمی‌شود.",
            # Liquidity is not measured yet; do not invent high/medium tiers.
            liquidity="UNKNOWN",
            management_fee=info["management_fee"],
        )
        items.append(row)

    return ApiResponse[ETFNavPremiumResponse](
        success=True,
        data=ETFNavPremiumResponse(
            items=items,
            best_opportunity=None,
            generated_at=utc_now_iso(),
        ),
    )


# ── 4. Arbitrage Scanner ───────────────────────────────────────


@router.get(
    "/arbitrage",
    summary="اسکنر آربیتراژ ETF طلا ↔ بازار فیزیکی",
)
async def get_arbitrage(
    service: GoldLiveService = Depends(get_gold_live_service),
) -> ApiResponse[dict[str, Any]]:
    live = await service.get_live_prices()
    oz_usd = float(live.get("gold_oz_usd") or 0)
    usd_irr = float(live.get("usd_irr") or 0)
    gold_18k = float(live.get("gold_18k_irr") or 0)

    if not (oz_usd and usd_irr and gold_18k):
        return ApiResponse[dict[str, Any]](
            success=False,
            data=None,
            error={"message": "داده‌های بازار برای محاسبه آربیتراژ کافی نیست"},
        )

    # Both legs must be observed prices. Only the 18k gram price is wired today;
    # an ETF traded price and a physical (melted) price are not, so the spread
    # would be a constructed constant. Report "unavailable" instead.
    return ApiResponse[dict[str, Any]](
        success=True,
        data={
            "available": False,
            "reason": "قیمت معاملاتی ETF و طلای آب‌شده به داده بازار متصل نیست؛ اسپرد ساخته نمی‌شود.",
            "missing_symbols": ["ETF_GOLD", "GOLD_MELTED"],
            "gold_18k_irr": gold_18k,
        },
    )


# ── 5. Futures Margin Calculator ──────────────────────────────


@router.post(
    "/futures/margin-calculator",
    summary="محاسبه مارجین، لیکوئیدیشن و Health Ratio (آتی سکه IME)",
    response_model=ApiResponse[FuturesMarginResponse],
)
async def post_margin_calculator(body: FuturesMarginRequest) -> ApiResponse[FuturesMarginResponse]:
    try:
        calc = FuturesRiskCalculator(leverage=body.leverage)
        result = calc.calculate(
            entry_price=body.entry_price,
            position_type=body.position_type,  # type: ignore[arg-type]
            quantity=body.quantity,
            current_price=body.current_price,
            account_equity=body.account_equity,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return ApiResponse[FuturesMarginResponse](
        success=True,
        data=FuturesMarginResponse(
            contract_value=result.contract_value,
            initial_margin=result.initial_margin,
            maintenance_margin=result.maintenance_margin,
            liquidation_price=result.liquidation_price,
            leverage=body.leverage,
            position_type=body.position_type,
            health_ratio=result.health_ratio,
            distance_to_liquidation_pct=result.distance_to_liquidation_pct,
            alert_level=result.alert_level,
            alert_message=result.alert_message,
            recommended_stop_loss=result.recommended_stop_loss,
        ),
    )


# ── 6. Futures Positions (DB) ─────────────────────────────────


@router.get(
    "/futures/positions",
    summary="لیست پوزیشن‌های آتی ثبت‌شده",
)
async def list_futures_positions(
    status: str | None = Query(None, description="OPEN / CLOSED / LIQUIDATED"),
    _: dict[str, Any] = Depends(get_current_user),
    service: GoldFuturesPositionService = Depends(get_gold_position_service),
) -> ApiResponse[list[dict[str, Any]]]:
    items = await service.list_positions(status=status)
    return ApiResponse[list[dict[str, Any]]](success=True, data=items)


@router.post(
    "/futures/positions",
    summary="ثبت پوزیشن آتی جدید",
)
async def open_futures_position(
    contract_symbol: str = Body(..., embed=True),
    position_type: str = Body(..., embed=True),
    entry_price: float = Body(..., embed=True),
    quantity: int = Body(..., embed=True),
    leverage: int = Body(10, embed=True),
    stop_loss: float | None = Body(None, embed=True),
    target_1: float | None = Body(None, embed=True),
    target_2: float | None = Body(None, embed=True),
    notes: str | None = Body(None, embed=True),
    _: dict[str, Any] = Depends(get_current_user),
    service: GoldFuturesPositionService = Depends(get_gold_position_service),
) -> ApiResponse[dict[str, Any]]:
    try:
        result = await service.open_position(
            contract_symbol=contract_symbol,
            position_type=position_type,
            entry_price=entry_price,
            quantity=quantity,
            leverage=leverage,
            stop_loss=stop_loss,
            target_1=target_1,
            target_2=target_2,
            notes=notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApiResponse[dict[str, Any]](success=True, data=result)


@router.post(
    "/futures/positions/{position_id}/close",
    summary="بستن پوزیشن آتی",
)
async def close_futures_position(
    position_id: str,
    exit_price: float = Body(..., embed=True),
    reason: str = Body("MANUAL", embed=True),
    _: dict[str, Any] = Depends(get_current_user),
    service: GoldFuturesPositionService = Depends(get_gold_position_service),
) -> ApiResponse[dict[str, Any]]:
    try:
        result = await service.close_position(position_id=position_id, exit_price=exit_price, reason=reason)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ApiResponse[dict[str, Any]](success=True, data=result)


@router.get(
    "/futures/health",
    summary="سلامت کل پورتفولیو آتی",
    response_model=ApiResponse[FuturesHealthResponse],
)
async def get_futures_health(
    _: dict[str, Any] = Depends(get_current_user),
    service: GoldFuturesPositionService = Depends(get_gold_position_service),
) -> ApiResponse[FuturesHealthResponse]:
    rows = await service.list_open_positions()
    positions: list[FuturesPosition] = []
    total_used = 0.0
    crit = warn = 0

    for r in rows:
        pos = FuturesPosition(
            id=r["id"],
            symbol=r["contract_symbol"],
            position_type=r["position_type"],
            entry_price=r["entry_price"],
            current_price=r.get("current_price"),
            quantity=r["quantity"],
            unrealized_pnl_pct=r.get("unrealized_pnl_pct"),
            unrealized_pnl_irr=r.get("unrealized_pnl"),
            liquidation_price=r["liquidation_price"],
            distance_to_liquidation_pct=r.get("distance_to_liquidation_pct"),
            health_ratio=r.get("health_ratio"),
            leverage=r["leverage"],
            status=r["status"],
        )
        positions.append(pos)
        total_used += r["initial_margin"]
        hr = r.get("health_ratio")
        if hr is not None:
            if hr < 1.2:
                crit += 1
            elif hr < 2.0:
                warn += 1

    return ApiResponse[FuturesHealthResponse](
        success=True,
        data=FuturesHealthResponse(
            positions=positions,
            total_used_margin=round(total_used, 2),
            total_equity=None,  # Account equity is not wired yet; 0 would be a fake value.
            aggregate_health_ratio=None,
            critical_count=crit,
            warning_count=warn,
        ),
    )


# ── 7. Kill-Switch ─────────────────────────────────────────────


@router.get(
    "/kill-switch",
    summary="وضعیت ACTIVE/WARNING/NORMAL سیستم هشدار بحرانی",
    response_model=ApiResponse[GoldKillSwitchStatus],
)
async def get_kill_switch(
    service: GoldLiveService = Depends(get_gold_live_service),
    db: AsyncSession = Depends(get_session),
) -> ApiResponse[GoldKillSwitchStatus]:
    # DOM-02: attempt to load the last 2 h of oz/usd prices from commodity_prices.
    # Until this is wired to TimescaleDB, return UNKNOWN so the dashboard can
    # distinguish "data unavailable" from an actual NORMAL condition.
    from datetime import timedelta

    from sqlalchemy import text as _text

    from core.time import utc_now_naive

    _cutoff = utc_now_naive() - timedelta(hours=2)
    oz_history: list[tuple] | None = None
    usd_history: list[tuple] | None = None
    _data_available = False

    try:
        rows = await db.execute(
            _text(
                "SELECT time, price FROM commodity_prices "
                "WHERE commodity IN ('gold_oz_usd', 'ounce') AND time >= :cutoff "
                "ORDER BY time ASC"
            ),
            {"cutoff": _cutoff},
        )
        oz_rows = rows.fetchall()
        if oz_rows:
            oz_history = [(r[0], float(r[1])) for r in oz_rows]
            _data_available = True

        rows2 = await db.execute(
            _text(
                "SELECT time, price FROM commodity_prices "
                "WHERE commodity IN ('usd_irr', 'usd') AND time >= :cutoff "
                "ORDER BY time ASC"
            ),
            {"cutoff": _cutoff},
        )
        usd_rows = rows2.fetchall()
        if usd_rows:
            usd_history = [(r[0], float(r[1])) for r in usd_rows]
            _data_available = True
    except Exception:
        pass  # table not yet populated; fall through to UNKNOWN

    live = await service.get_live_prices()

    if not _data_available:
        # Cannot evaluate rules 1 and 2 without price history — return UNKNOWN
        # rather than the misleading NORMAL the evaluator would produce with
        # oz_history=None. Rule 3 (systemic freeze) uses market_frozen which
        # also still requires a feed, so stay UNKNOWN until both are wired.
        return ApiResponse[GoldKillSwitchStatus](
            success=True,
            data=GoldKillSwitchStatus(
                status="UNKNOWN",
                reason="price_history_unavailable",
                data_available=False,
                directive="قبل از اتکا به نتیجه، فید تاریخچه قیمت را وصل کنید (DOM-02)",
            ),
        )

    eval_result = evaluate_kill_switch(
        current_oz_usd=float(live.get("gold_oz_usd") or 0),
        current_usd_irr=float(live.get("usd_irr") or 0),
        oz_history=oz_history,
        usd_history=usd_history,
        market_frozen=False,
    )
    return ApiResponse[GoldKillSwitchStatus](
        success=True,
        data=GoldKillSwitchStatus(
            status=eval_result.status,
            reason=eval_result.reason,
            triggered_at=eval_result.triggered_at,
            active_rules=eval_result.active_rules,
            directive=eval_result.directive,
            data_available=True,
        ),
    )


# ── 8. Live domestic gold prices (TGJU) ───────────────────────


@router.get(
    "/domestic-prices",
    summary="قیمت لحظه‌ای طلا و سکه (TGJU)",
    description="قیمت‌های 18 عیار، 24 عیار، امامی، بهار، نیم سکه و ربع سکه از call3.tgju.org",
)
async def get_domestic_gold_prices(
    gold_type: str | None = Query(None, description="bahar_azadi | nim_azadi | rob_azadi | gerami | geram18 | geram24"),
    provider=Depends(get_domestic_gold_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(gold_type=gold_type)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False, data=[], error={"message": result.error, "code": "SOURCE_UNAVAILABLE"}
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/fx-rates",
    summary="نرخ ارز (TGJU)",
    description="نرخ دلار و درهم در برابر تومان از call3.tgju.org",
)
async def get_domestic_fx_rates(
    pair: str | None = Query(None, description="USD_IRR | AED_IRR"),
    provider=Depends(get_domestic_fx_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(pair=pair)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False, data=[], error={"message": result.error, "code": "SOURCE_UNAVAILABLE"}
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/global-prices",
    summary="قیمت بین‌المللی طلا و فلزات گران‌بها",
    description="XAU/USD از goldapi.io یا OKX PAXG (رایگان)؛ XAG/USD و XPT/USD با کلید goldapi",
)
async def get_global_gold_prices(
    benchmark: str | None = Query(None, description="XAU_USD | XAG_USD | XPT_USD"),
    provider=Depends(get_global_gold_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(benchmark=benchmark)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False, data=[], error={"message": result.error, "code": "SOURCE_UNAVAILABLE"}
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


# ── 9. IME Futures Catalog (proxy) ────────────────────────────


@router.get(
    "/ime/futures",
    summary="لیست قراردادهای آتی IME (proxy به BrsApi)",
)
async def get_ime_futures(
    brsapi=Depends(get_brsapi_query_service),
) -> ApiResponse[list[dict[str, Any]]]:
    try:
        rows = await brsapi.get_ime_futures()
    except Exception:
        logger.exception("IME futures fetch failed")
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": "IME market data is temporarily unavailable", "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=rows)


@router.get(
    "/ime/physical-trades",
    summary="معاملات فیزیکی بورس کالا",
)
async def get_ime_physical_trades(
    brsapi=Depends(get_brsapi_query_service),
) -> ApiResponse[list[dict[str, Any]]]:
    try:
        rows = await brsapi.get_ime_physical_trades()
    except Exception:
        logger.exception("IME physical trades fetch failed")
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": "IME market data is temporarily unavailable", "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=rows)


# ── Economic Calendar ─────────────────────────────────────────────────────────

@router.get(
    "/calendar/forex-factory",
    summary="تقویم اقتصادی Forex Factory",
)
async def get_forex_factory_calendar(
    country: str | None = Query(None, description="کد کشور (مثلاً US یا EUR)"),
    min_impact: str = Query("High", description="حداقل اهمیت: High | Medium | Low"),
    provider=Depends(get_forex_factory_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(country=country, min_impact=min_impact)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/news/finnhub",
    summary="اخبار بازار Finnhub (رایگان — GET /news)",
)
async def get_finnhub_news(
    category: str = Query("general", description="general | forex | crypto | merger"),
    limit: int = Query(50, ge=1, le=200, description="تعداد مقالات"),
    provider=Depends(get_finnhub_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(category=category, limit=limit)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/calendar/earnings",
    summary="تقویم درآمد شرکت‌ها Finnhub (رایگان — 1 ماه)",
)
async def get_finnhub_earnings(
    from_date: str | None = Query(None, description="تاریخ شروع YYYY-MM-DD"),
    to_date: str | None = Query(None, description="تاریخ پایان YYYY-MM-DD"),
    symbol: str | None = Query(None, description="نماد سهام (مثلاً AAPL)"),
    provider=Depends(get_finnhub_earnings_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(from_date=from_date, to_date=to_date, symbol=symbol)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/calendar/fmp",
    summary="تقویم اقتصادی Financial Modeling Prep",
)
async def get_fmp_calendar(
    from_date: str | None = Query(None, description="تاریخ شروع YYYY-MM-DD"),
    to_date: str | None = Query(None, description="تاریخ پایان YYYY-MM-DD"),
    country: str | None = Query(None, description="کد کشور (مثلاً US)"),
    provider=Depends(get_fmp_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(from_date=from_date, to_date=to_date, country=country)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/news/gold-sentiment",
    summary="شاخص‌های کلان اقتصاد آمریکا (Alpha Vantage — رایگان)",
)
async def get_gold_news_sentiment(
    limit: int = Query(3, ge=1, le=12, description="تعداد نقاط داده برای هر شاخص"),
    provider=Depends(get_alpha_vantage_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(limit_per_series=limit)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/news/rss",
    summary="اخبار RSS طلا — بین‌المللی و داخلی",
)
async def get_gold_news_rss(
    category: str | None = Query(None, description="international | domestic"),
    language: str | None = Query(None, description="en | fa"),
    limit: int = Query(50, ge=1, le=200, description="تعداد اخبار"),
    provider=Depends(get_gold_news_rss_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(category=category, language=language, limit=limit)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/news/rss/domestic",
    summary="اخبار داخلی طلا و ارز (سنا، ایبنا، tgju)",
)
async def get_gold_news_rss_domestic(
    limit: int = Query(30, ge=1, le=100, description="تعداد اخبار"),
    provider=Depends(get_gold_news_rss_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(category="domestic", limit=limit)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)


@router.get(
    "/news/rss/international",
    summary="اخبار بین‌المللی طلا (Kitco، FXStreet، Reuters)",
)
async def get_gold_news_rss_international(
    limit: int = Query(30, ge=1, le=100, description="تعداد اخبار"),
    provider=Depends(get_gold_news_rss_provider),
) -> ApiResponse[list[dict[str, Any]]]:
    result = await provider.fetch(category="international", limit=limit)
    if not result.success:
        return ApiResponse[list[dict[str, Any]]](
            success=False,
            data=[],
            error={"message": result.error, "code": "SOURCE_UNAVAILABLE"},
        )
    return ApiResponse[list[dict[str, Any]]](success=True, data=result.value)
