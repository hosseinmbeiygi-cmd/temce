from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.dependencies import get_current_user, require_user_for_writes
from apps.api.dependencies import require_roles as require_any_role
from core.config import settings
from core.logging import get_logger
from schemas.common.responses import ApiResponse

logger = get_logger(__name__)

# Reference market data: anonymous visitors may read it, but never mutate it.
# Distinct from the role-gated lists below, and from the old _optional_auth,
# which let anonymous callers through on every method.
_public_read = [Depends(require_user_for_writes)]

# Role-based dependencies (require_any_role: user must have ANY of the listed roles)
_require_analyst = [Depends(require_any_role("analyst", "admin"))]
_require_admin = [Depends(require_any_role("admin"))]
_require_user = [Depends(require_any_role("user", "analyst", "admin"))]

_ENDPOINTS = [
    {"path": "/ingestion", "tag": "Ingestion", "description": "Ingestion service boundary (BrsApi/CODAL) — standalone-ready"},
    {"path": "/health", "tag": "Health", "description": "Health check"},
    {"path": "/golddesk", "tag": "GoldDesk SaaS", "description": "Scoped-token Gold/FX analysis surface (SaaS tiers)"},
    {
        "path": "/chat",
        "tag": "Chat",
        "description": "AI chatbot for market questions",
    },
    {
        "path": "/auth",
        "tag": "Authentication",
        "description": "Login, register, token refresh",
    },
    {"path": "/alerts", "tag": "Alerts", "description": "Price & indicator alerts"},
    {"path": "/market", "tag": "Market", "description": "Market overview & indices"},
    {
        "path": "/instruments",
        "tag": "Symbols",
        "description": "Stock & instrument data",
    },
    {
        "path": "/symbols",
        "tag": "Symbols",
        "description": "Static symbol catalog & search (DB-free)",
    },
    {
        "path": "/quotes",
        "tag": "Quotes",
        "description": "Real-time & historical quotes",
    },
    {"path": "/orderbooks", "tag": "Orderbooks", "description": "Order book snapshots"},
    {"path": "/trades", "tag": "Trades", "description": "Trade history"},
    {"path": "/signals", "tag": "Signals", "description": "Trading signals"},
    {
        "path": "/recommendations",
        "tag": "Recommendations",
        "description": "Buy/sell recommendations",
    },
    {"path": "/indicators", "tag": "Indicators", "description": "Technical indicators"},
    {"path": "/codal", "tag": "Codal", "description": "Codal disclosures"},
    {"path": "/news", "tag": "News", "description": "Market news"},
    {"path": "/macro", "tag": "Macro", "description": "Macroeconomic data"},
    {
        "path": "/fundamental",
        "tag": "Fundamental",
        "description": "Fundamental analysis",
    },
    {"path": "/backtests", "tag": "Backtests", "description": "Strategy backtesting"},
    {"path": "/ml", "tag": "ML", "description": "Machine learning models"},
    {"path": "/reports", "tag": "Reports", "description": "Generated reports"},
    {
        "path": "/smart-money",
        "tag": "Smart Money",
        "description": "Smart money flow analysis",
    },
    {
        "path": "/analysis",
        "tag": "Analysis",
        "description": "Technical & sentiment analysis",
    },
    {
        "path": "/anomalies",
        "tag": "Anomalies",
        "description": "Price & volume anomaly detection",
    },
    {"path": "/alpha", "tag": "Alpha", "description": "Alpha generation"},
    {"path": "/risk", "tag": "Risk", "description": "Risk management"},
    {
        "path": "/screener",
        "tag": "Screener",
        "description": "Smart money stock screener",
    },
    {
        "path": "/saved-filters",
        "tag": "Saved Filters",
        "description": "User-saved screener filter presets",
    },
    {
        "path": "/screener110",
        "tag": "Screener110",
        "description": "110-column CANSLIM screener — populate profiles & run model",
    },
    {
        "path": "/stock-assistant",
        "tag": "Stock Assistant",
        "description": "Conversational Q&A stock assistant",
    },
    {
        "path": "/assistant",
        "tag": "Unified Assistant",
        "description": "Unified conversational assistant — execute commands across all features",
    },
    {"path": "/tests", "tag": "Tests", "description": "Test runner"},
    {"path": "/portfolios", "tag": "Portfolios", "description": "Portfolio management"},
    {
        "path": "/pre-buy",
        "tag": "Pre-Buy",
        "description": "بانک سؤالات پیش از خرید — برگهٔ تصمیم ۱۱ مرحله‌ای با شروط ستاره‌ای",
    },
    {"path": "/watchlist", "tag": "Watchlist", "description": "User watchlists"},
    {"path": "/dashboard", "tag": "Admin Dashboard", "description": "Admin dashboard"},
    {
        "path": "/data-import",
        "tag": "Data Import",
        "description": "CSV & bulk data import",
    },
    {
        "path": "/economic-calendar",
        "tag": "Economic Calendar",
        "description": "Economic events calendar",
    },
    {
        "path": "/brsapi",
        "tag": "BrsApi",
        "description": "Commodities, crypto, global data",
    },
    {
        "path": "/market-insights",
        "tag": "Market Insights",
        "description": "Fake queues, accumulation, manipulation, fear-greed, market health, block trades",
    },
    {
        "path": "/decision-engine",
        "tag": "Decision Engine",
        "description": "Enterprise architecture data & decisions for the Decision Support System",
    },
    {
        "path": "/market-info",
        "tag": "Market Info",
        "description": "Industries & funds list (market-info namespace)",
    },
    {
        "path": "/screener-v2",
        "tag": "Smart Screener V2",
        "description": "Advanced analytics screener, compare & sector analysis",
    },
    {
        "path": "/system",
        "tag": "System",
        "description": "Kill switch + permission check (incident operations)",
    },
]


class Router:
    def setup(self) -> APIRouter:
        router = APIRouter()

        @router.get("", summary="API root", description="List all available endpoints")
        async def api_root() -> ApiResponse[dict]:
            # Build the list dynamically from the actually-mounted routes so it
            # never drifts from the real API surface (HTTP-05: static list had
            # only 45 of 80 mounts; duplicated maintenance burden).
            seen: set[str] = set()
            endpoints: list[dict[str, str]] = []
            for route in router.routes:
                raw_path: str = getattr(route, "path", "") or ""
                prefix = "/" + raw_path.strip("/").split("/")[0]
                if prefix == "/" or prefix in seen:
                    continue
                seen.add(prefix)
                tags: list[str] = getattr(route, "tags", []) or []
                tag = tags[0] if tags else prefix.lstrip("/").replace("-", " ").title()
                endpoints.append({"path": prefix, "tag": tag})
            # Preserve documented descriptions from the static catalogue for
            # entries that exist there; fill the rest with auto-generated names.
            desc_map = {e["path"]: e.get("description", "") for e in _ENDPOINTS}
            for ep in endpoints:
                ep["description"] = desc_map.get(ep["path"], "")
            return ApiResponse[dict](
                success=True,
                data={
                    "version": "v1",
                    "endpoints": endpoints,
                },
            )

        # ── API-05 decision: seven routers stay unmounted (2026-10-29) ──
        # Their modules exist in ``apps/api/endpoints`` but are deliberately not
        # mounted; a guard test (``tests/unit/api/test_api05_mount_decisions.py``)
        # fails if one is mounted without updating this record.
        #   * symbol_alerts, proposals, sentiment — the backing subsystem is only
        #     reachable through these routers (dead code). ``/alerts`` already
        #     serves the hardened, owner-scoped equivalent of symbol_alerts.
        #     Removal needs the owner's approval (files are never deleted here).
        #   * monitoring — no Prometheus scrape is configured, and mounting
        #     ``/metrics`` / ``/data-quality`` unauthenticated would expose
        #     internal counters and DB diagnostics for no consumer.
        #   * scanner — POST /scan runs a full-market scan; the service is
        #     already exercised by the mounted backtests surface, and no UI
        #     calls these routes, so mounting only adds a costly surface.
        #   * ime — read-only duplicates of the mounted ``/gold/ime`` futures
        #     surface (plus routes with no consumer).
        #   * comprehensive_analysis — overlaps the mounted ``/analysis/overview``.
        # Revisit condition: a real consumer (scraper, UI tab) plus auth/role
        # scoping for the route in question.

        # ── Lazy imports: all endpoint routers ─────────────────────────
        # These are imported here (not at module level) so that importing
        # the Router class (~300ms) doesn't trigger loading every endpoint
        # module (tens of seconds cumulative).  Each endpoint loads only when setup()
        # is called, which happens once at app creation time.
        from apps.admin.dashboard import router as admin_dashboard_router
        from apps.api.endpoints.alert_monitors import router as alert_monitors_router
        from apps.api.endpoints.alerts import router as alerts_router
        from apps.api.endpoints.alpha import router as alpha_router
        from apps.api.endpoints.analysis import router as analysis_router
        from apps.api.endpoints.anomalies import router as anomalies_router
        from apps.api.endpoints.assistant import router as assistant_router
        from apps.api.endpoints.auth import router as auth_router
        from apps.api.endpoints.backtests import router as backtests_router
        from apps.api.endpoints.brsapi import router as brsapi_router
        from apps.api.endpoints.chat import router as chat_router
        from apps.api.endpoints.codal import router as codal_router
        from apps.api.endpoints.codal_accounting import router as codal_accounting_router
        from apps.api.endpoints.codal_audit import router as codal_audit_router
        from apps.api.endpoints.codal_professional import router as codal_professional_router
        from apps.api.endpoints.compose import router as compose_router
        from apps.api.endpoints.data_admin import router as data_admin_router
        from apps.api.endpoints.data_import import router as data_import_router
        from apps.api.endpoints.decision_engine import router as decision_engine_router
        from apps.api.endpoints.economic_calendar import router as economic_calendar_router
        from apps.api.endpoints.entitlements import router as entitlements_router
        from apps.api.endpoints.forecast import router as forecast_router
        from apps.api.endpoints.forecast_engine import router as forecast_engine_router
        from apps.api.endpoints.fundamental import router as fundamental_router
        from apps.api.endpoints.funds import router as funds_router
        from apps.api.endpoints.funds_compliance import router as funds_compliance_router
        from apps.api.endpoints.funds_ledger import router as funds_ledger_router
        from apps.api.endpoints.funds_nav import router as funds_nav_router
        from apps.api.endpoints.funds_regulator import router as funds_regulator_router
        from apps.api.endpoints.funds_v2 import router as funds_v2_router
        from apps.api.endpoints.gold import router as gold_core_router
        from apps.api.endpoints.gold_analytics import router as gold_analytics_router
        from apps.api.endpoints.golddesk import router as golddesk_router
        from apps.api.endpoints.health import router as health_router
        from apps.api.endpoints.indicators import router as indicators_router
        from apps.api.endpoints.ingestion import router as ingestion_router
        from apps.api.endpoints.jobs import router as jobs_router
        from apps.api.endpoints.macro import router as macro_router
        from apps.api.endpoints.market import router as market_router
        from apps.api.endpoints.market_dashboard import router as market_dashboard_router
        from apps.api.endpoints.market_info import router as market_info_router
        from apps.api.endpoints.market_insights import router as market_insights_router
        from apps.api.endpoints.market_watch import router as market_watch_router
        from apps.api.endpoints.ml import router as ml_router
        from apps.api.endpoints.multi_market_signals import router as multi_market_signals_router
        from apps.api.endpoints.news import router as news_router
        from apps.api.endpoints.news_tag_map_admin import router as news_tag_map_admin_router
        from apps.api.endpoints.options import router as options_router
        from apps.api.endpoints.options_frontend import router as options_frontend_router
        from apps.api.endpoints.options_strategy import router as options_strategy_router
        from apps.api.endpoints.orderbooks import router as orderbooks_router
        from apps.api.endpoints.paper_trading import router as paper_trading_router
        from apps.api.endpoints.portfolios import router as portfolios_router
        from apps.api.endpoints.pre_buy import router as pre_buy_router
        from apps.api.endpoints.queue_analysis import router as queue_analysis_router
        from apps.api.endpoints.quotes import router as quotes_router
        from apps.api.endpoints.recommendations import router as recommendations_router
        from apps.api.endpoints.reports import router as reports_router
        from apps.api.endpoints.risk import router as risk_router
        from apps.api.endpoints.saved_filters import router as saved_filters_router
        from apps.api.endpoints.screener import router as screener_router
        from apps.api.endpoints.screener110 import router as screener110_router
        from apps.api.endpoints.screener_v2 import router as screener_v2_router
        from apps.api.endpoints.signal_insights import router as signal_insights_router
        from apps.api.endpoints.signals import router as signals_router
        from apps.api.endpoints.smart_money import router as smart_money_router
        from apps.api.endpoints.stock_assistant import router as stock_assistant_router
        from apps.api.endpoints.stocks_v2 import router as stocks_v2_router
        from apps.api.endpoints.symbol_search import router as symbol_search_router
        from apps.api.endpoints.symbols import router as symbols_router
        from apps.api.endpoints.system import router as system_router
        from apps.api.endpoints.tabdeal import router as tabdeal_router
        from apps.api.endpoints.tables import router as tables_router
        from apps.api.endpoints.tests_runner import router as tests_router
        from apps.api.endpoints.trades import router as trades_router
        from apps.api.endpoints.watchlist import router as watchlist_router
        from apps.api.endpoints.websocket import router as websocket_router

        # Health and auth routers are intentionally unprotected
        router.include_router(health_router, prefix="/health", tags=["Health"])
        # GoldDesk SaaS surface — scoped API tokens (منشور بخش ۴), no JWT session.
        router.include_router(golddesk_router, prefix="/golddesk", tags=["GoldDesk SaaS"])
        # Pure gold calculators (physical, Black-76, options, futures, macro).
        # They read no account data, so they stay public like market quotes.
        router.include_router(
            gold_analytics_router,
            prefix="/gold/analytics",
            tags=["Gold Analytics"],
        )
        # Gold calculators and the IME futures surface the GoldDesk frontend
        # calls (``/gold/live-prices``, ``/gold/etf-nav-premium``,
        # ``/gold/futures/*``, ``/gold/kill-switch``). The futures positions are
        # somebody's own money, so the whole mount requires a real user.
        router.include_router(
            gold_core_router,
            prefix="/gold",
            tags=["Gold"],
            dependencies=_require_user,
        )
        # GoldDesk personal surface (طلا/سکه/صندوق/پرتفوی). It carries its own
        # ``/gold`` prefix, so it is mounted as ``/api/v1/gold/...`` — the paths
        # the GoldDesk frontend (``lib/goldApi.ts``) already calls. Without this
        # include the whole personal surface was unreachable over HTTP.
        try:
            from src.gold_desk.api import anonymous_router as gold_desk_public_router
            from src.gold_desk.api import router as gold_desk_personal_router

            # Liveness probe + the spec card the pre-login /markets pages read.
            router.include_router(gold_desk_public_router, tags=["GoldDesk"])
            # The personal surface (portfolio, alerts, tokens, chat, trades, …)
            # is somebody's own money and position data: it requires a real user
            # like every other personal mount. The frontend already sends the
            # access token on every goldApi call, so nothing else changes.
            router.include_router(
                gold_desk_personal_router, tags=["GoldDesk"], dependencies=_require_user
            )
        except Exception:  # noqa: BLE001 — optional surface; never block startup
            # Phase 0: a silent warning hid a broken mount before. Keep startup
            # non-fatal, but log the full traceback so a 404 storm is traceable.
            logger.exception("GoldDesk personal router not mounted")
            # Production must fail closed: a 404 storm on /gold is worse than a
            # failed deploy, and P1-01 showed how easily this hides.
            if settings.environment in {"production", "staging"}:
                raise
        router.include_router(auth_router, prefix="/auth", tags=["Authentication"])
        # Reference market data may be read by anonymous visitors (the landing and
        # /markets pages render before login); every write still needs a token.
        # Alert engine (monitored instruments, portfolio risk, notifications). Mounted
        # before the threshold-alert router so its fixed paths win over ``/{alert_id}``.
        router.include_router(alert_monitors_router, prefix="/alerts", tags=["Alerts"], dependencies=_require_user)
        router.include_router(alerts_router, prefix="/alerts", tags=["Alerts"], dependencies=_require_user)
        router.include_router(
            market_router,
            prefix="/market",
            tags=["Market"],
            dependencies=_public_read,
        )
        router.include_router(
            market_dashboard_router,
            prefix="/market-dashboard",
            tags=["Market Dashboard"],
            dependencies=_public_read,
        )
        router.include_router(
            market_watch_router,
            prefix="/market-watch",
            tags=["Market Watch"],
            dependencies=_public_read,
        )
        router.include_router(
            symbols_router,
            prefix="/instruments",
            tags=["Symbols"],
            dependencies=_public_read,
        )
        # DB-free static symbol catalog & search — works without PostgreSQL.
        router.include_router(
            symbol_search_router,
            prefix="/symbols",
            tags=["Symbols"],
            dependencies=_public_read,
        )
        router.include_router(
            quotes_router,
            prefix="/quotes",
            tags=["Quotes"],
            dependencies=_public_read,
        )
        router.include_router(
            orderbooks_router,
            prefix="/orderbooks",
            tags=["Orderbooks"],
            dependencies=_public_read,
        )
        router.include_router(
            trades_router,
            prefix="/trades",
            tags=["Trades"],
            dependencies=_public_read,
        )
        router.include_router(signals_router,
            prefix="/signals",
            tags=["Signals"],
            dependencies=_require_user,
        )
        router.include_router(
            recommendations_router,
            prefix="/recommendations",
            tags=["Recommendations"],
            dependencies=_require_user,
        )
        router.include_router(
            indicators_router,
            prefix="/indicators",
            tags=["Indicators"],
            dependencies=_public_read,
        )
        router.include_router(
            chat_router, prefix="/chat", tags=["Chat"], dependencies=_require_user
        )
        router.include_router(
            codal_router, prefix="/codal", tags=["Codal"], dependencies=_public_read
        )
        router.include_router(
            codal_accounting_router,
            prefix="/codal-accounting",
            tags=["Codal Accounting"],
            dependencies=_public_read,
        )
        router.include_router(
            codal_audit_router,
            prefix="/codal-audit",
            tags=["Codal Audit"],
            dependencies=_public_read,
        )
        # DOM-10: /codal-professional hosts computationally heavy ISA/IFRS
        # endpoints (risk-assessment, materiality, forensic, audit-program,
        # going-concern). These are GET-only but require significant CPU. Scope
        # them to authenticated users to prevent anonymous abuse.
        router.include_router(
            codal_professional_router,
            prefix="/codal-professional",
            tags=["Codal Professional"],
            dependencies=_require_user,
        )
        router.include_router(data_import_router,
            prefix="/data-import",
            tags=["Data Import"],
            dependencies=_require_admin,
        )
        router.include_router(
            economic_calendar_router,
            prefix="/economic-calendar",
            tags=["Economic Calendar"],
            dependencies=_require_user,
        )
        router.include_router(
            news_router, prefix="/news", tags=["News"], dependencies=_public_read
        )
        # News tag→symbol mapping administration (§20.7) — admin only.
        router.include_router(
            news_tag_map_admin_router,
            prefix="/news-tag-map",
            tags=["News Admin"],
            dependencies=_require_admin,
        )
        router.include_router(
            jobs_router, prefix="/jobs", tags=["Jobs"], dependencies=_require_admin
        )
        router.include_router(
            macro_router, prefix="/macro", tags=["Macro"], dependencies=_public_read
        )
        router.include_router(
            fundamental_router,
            prefix="/fundamental",
            tags=["Fundamental Analysis"],
            dependencies=_require_user,
        )
        router.include_router(backtests_router,
            prefix="/backtests",
            tags=["Backtests"],
            dependencies=_require_user,
        )
        router.include_router(ml_router, prefix="/ml", tags=["ML"], dependencies=_require_user)
        router.include_router(
            multi_market_signals_router,
            prefix="/multi-market-signals",
            tags=["Multi-Market Signals"],
            dependencies=_require_user,
        )
        router.include_router(
            reports_router,
            prefix="/reports",
            tags=["Reports"],
            dependencies=_require_user,
        )
        router.include_router(
            smart_money_router,
            prefix="/smart-money",
            tags=["Smart Money"],
            dependencies=_require_user,
        )
        router.include_router(
            analysis_router,
            prefix="/analysis",
            tags=["Analysis"],
            dependencies=_require_user,
        )
        router.include_router(
            anomalies_router,
            prefix="/anomalies",
            tags=["Anomalies"],
            dependencies=_require_user,
        )
        router.include_router(
            alpha_router, prefix="/alpha", tags=["Alpha"], dependencies=_require_user
        )
        router.include_router(
            risk_router, prefix="/risk", tags=["Risk"], dependencies=_require_user
        )
        router.include_router(
            funds_router,
            prefix="/funds",
            tags=["Funds"],
            dependencies=_public_read,
        )
        router.include_router(
            funds_nav_router,
            prefix="/funds/v2/nav",
            tags=["Funds NAV"],
            dependencies=_require_admin,
        )
        router.include_router(
            funds_ledger_router,
            prefix="/funds/v2/ledger",
            tags=["Funds Ledger"],
            dependencies=_require_admin,
        )
        router.include_router(
            funds_compliance_router,
            prefix="/funds/v2/compliance",
            tags=["Funds Compliance"],
            dependencies=_require_admin,
        )
        router.include_router(
            funds_regulator_router,
            prefix="/funds/v2/regulator",
            tags=["Funds Regulator"],
            dependencies=_require_user,
        )
        router.include_router(
            funds_v2_router,
            prefix="/funds/v2",
            tags=["Funds V2"],
            dependencies=_require_user,
        )
        router.include_router(
            stocks_v2_router,
            prefix="/stocks/v2",
            tags=["Stocks V2"],
            dependencies=_require_user,
        )
        router.include_router(
            options_router,
            prefix="/options",
            tags=["Options"],
            dependencies=_public_read,
        )
        router.include_router(
            options_strategy_router,
            prefix="/options",
            tags=["Options Strategy"],
            dependencies=_public_read,
        )
        router.include_router(
            options_frontend_router,
            prefix="/api/options",
            tags=["Options Frontend"],
            dependencies=_public_read,
        )
        router.include_router(
            forecast_router,
            prefix="/forecast",
            tags=["Forecast"],
            dependencies=_require_user,
        )
        router.include_router(
            forecast_engine_router,
            prefix="/forecast-engine",
            tags=["Forecast Engine"],
            dependencies=_require_user,
        )
        router.include_router(
            saved_filters_router,
            prefix="/saved-filters",
            tags=["Saved Filters"],
            dependencies=_require_user,
        )
        router.include_router(
            screener_router,
            prefix="/screener",
            tags=["Screener"],
            dependencies=_require_user,
        )
        router.include_router(
            screener110_router,
            prefix="/screener110",
            tags=["Screener110"],
            dependencies=_require_user,
        )
        router.include_router(
            screener_v2_router,
            prefix="/screener-v2",
            tags=["Smart Screener V2"],
            dependencies=_require_user,
        )
        router.include_router(
            stock_assistant_router,
            prefix="/stock-assistant",
            tags=["Stock Assistant"],
            dependencies=_require_user,
        )
        router.include_router(
            assistant_router,
            prefix="/assistant",
            tags=["Unified Assistant"],
            dependencies=_require_user,
        )
        # Running the test-suite spawns a subprocess on the server — admin-only.
        router.include_router(
            tests_router, prefix="/tests", tags=["Tests"], dependencies=_require_admin
        )
        router.include_router(portfolios_router,
            prefix="/portfolios",
            tags=["Portfolios"],
            dependencies=_require_user,
        )
        router.include_router(
            paper_trading_router,
            prefix="/paper-trading",
            tags=["Paper Trading"],
            dependencies=_require_user,
        )
        # The bank itself is public content; every sheet endpoint enforces a real user
        # per-endpoint because it also needs the caller's id to scope ownership.
        # Reads (catalogue/instruments) stay anonymous; writes still require a JWT
        # (require_user_for_writes) — the sheet routes add get_current_user themselves.
        router.include_router(
            pre_buy_router,
            prefix="/pre-buy",
            tags=["Pre-Buy"],
            dependencies=_public_read,
        )
        router.include_router(
            watchlist_router,
            prefix="/watchlist",
            tags=["Watchlist"],
            dependencies=_require_user,
        )
        router.include_router(
            admin_dashboard_router,
            prefix="/dashboard",
            tags=["Admin Dashboard"],
            dependencies=_require_admin,
        )
        router.include_router(
            entitlements_router,
            prefix="/admin/entitlements",
            tags=["Entitlements"],
            dependencies=_require_admin,
        )
        # Mounted under /market-info so its /funds and /industries routes do not
        # collide with the dedicated funds_router (mounted at /funds).
        router.include_router(
            market_info_router,
            prefix="/market-info",
            tags=["Market Info"],
            dependencies=_public_read,
        )
        # BrsApi endpoints (commodities, crypto, global data).
        # /manage/* routes carry their own admin-gate dependency (declared on
        # each route in endpoints/brsapi.py) because they burn the BrsApi
        # daily quota and can run for hours.
        router.include_router(
            brsapi_router,
            prefix="/brsapi",
            tags=["BrsApi"],
            dependencies=_require_user,
        )
        # Tabdeal exchange integration
        router.include_router(
            tabdeal_router,
            prefix="/tabdeal",
            tags=["Tabdeal"],
            # Tabdeal currently uses one server-side exchange credential and
            # its persisted account/order/trade rows have no owner scope.
            # Keep the integration available to the private superuser while
            # fail-closed for ordinary SaaS users until tenant-scoped
            # credentials and migrations exist.
            dependencies=_require_admin,
        )
        # Table browser exposes arbitrary database metadata/rows; keep it
        # restricted to administrators (never anonymous or optional-auth).
        router.include_router(
            tables_router,
            prefix="/tables",
            tags=["Tables"],
            dependencies=_require_admin,
        )
        # Data admin — central ingestion & storage console aggregation.
        # Admin-only: aggregates job stats, queue depths, table freshness.
        router.include_router(
            data_admin_router,
            prefix="/data-admin",
            tags=["Data Admin"],
            dependencies=_require_admin,
        )
        # Strategy Composition
        router.include_router(
            compose_router,
            prefix="/compose",
            tags=["Strategy Composition"],
            dependencies=_require_user,
        )
        # Market Insights (fake queues, accumulation, manipulation, fear-greed, etc.)
        router.include_router(
            market_insights_router,
            prefix="/market-insights",
            tags=["Market Insights"],
            dependencies=_require_user,
        )
        # Signal Insights (accuracy, backtesting, walk-forward, ensemble)
        router.include_router(signal_insights_router,
            prefix="/signal-insights",
            tags=["Signal Insights"],
            dependencies=_require_analyst,
        )
        # Decision Engine Architecture API
        router.include_router(
            decision_engine_router,
            prefix="/decision-engine",
            tags=["Decision Engine"],
            dependencies=_require_user,
        )
        # Queue Analysis (Phase 1 — real queue detection from TSETMC data)
        router.include_router(
            queue_analysis_router,
            prefix="/queue-analysis",
            tags=["Queue Analysis"],
            dependencies=_require_user,
        )
        # WebSocket for real-time market data
        # HTTP-13: no mount-level dependencies here by design — browsers cannot
        # attach an Authorization header to a WebSocket handshake, so auth is
        # handled per-endpoint via a signed one-time ticket query parameter
        # (see /ws/ticket).  A mount-level Depends would run before the upgrade
        # and reject unauthenticated connections before they can present their
        # ticket, breaking the two-step (HTTP → WS) auth flow.
        router.include_router(
            websocket_router,
            prefix="/ws",
            tags=["WebSocket"],
        )
        # Armor Precompute WS (separate from market WS) — /ws/precompute
        from apps.api.endpoints.precompute_ws import router as precompute_ws_router

        # HTTP-13: same ticket-based auth rationale as /ws above.
        router.include_router(
            precompute_ws_router,
            prefix="/ws",
            tags=["Armor WS"],
        )
        # Q2 P1 — Ingestion service boundary (standalone-ready)
        router.include_router(
            ingestion_router,
            prefix="/ingestion",
            tags=["Ingestion"],
            dependencies=_require_admin,
        )
        # Armor Dashboard — API for the Armor Dashboard (celery + next.js stack)
        from apps.api.endpoints.precompute import dashboard_router as armor_dashboard_router
        from apps.api.endpoints.precompute import router as precompute_router
        from apps.api.endpoints.precompute import symbols_router as armor_symbols_router

        router.include_router(
            precompute_router,
            prefix="/precompute",
            tags=["Armor Precompute"],
            dependencies=_require_user,
        )
        router.include_router(
            armor_dashboard_router,
            prefix="/dashboard",
            tags=["Armor Dashboard"],
            dependencies=_require_user,
        )
        router.include_router(
            armor_symbols_router,
            prefix="/symbols",
            tags=["Armor Symbols"],
            dependencies=_require_user,
        )
        # System administration (kill switch + permission check, §15.3 + §19.3).
        # Defence-in-depth: a mount-level authentication check ensures the JWT
        # is valid on every system route even if a per-endpoint guard is
        # accidentally omitted in the future (HTTP-13). It must be
        # authentication-only: ``_require_user`` whitelists user/analyst/admin
        # and would lock trader/quant/risk roles out of ``permissions/check``.
        # Per-endpoint require_roles("admin") still gates the sensitive
        # operations inside the router.
        router.include_router(
            system_router,
            prefix="",
            tags=["System"],
            dependencies=[Depends(get_current_user)],
        )
        return router
