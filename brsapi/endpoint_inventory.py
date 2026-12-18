"""Machine-readable audit of BrsApi endpoint-to-data ownership."""

from __future__ import annotations

from typing import Any

from brsapi.config import BrsApiEndpoints
from brsapi.jobs.registry import BRsAPI_SYNC_JOBS, BrsApiJobRegistry

_SERVICE_CONSUMERS: dict[str, list[str]] = {
    "ALL_SYMBOLS": [
        "BrsApiSyncService.sync_all_symbols",
        "BrsApiSyncService.sync_all_symbols_by_types (types 1..5, concurrent fetch)",
        "full-market backfill jobs",
    ],
    "SYMBOL_DETAIL": ["BrsApiSyncService.sync_symbol_detail", "brsapi_symbol_details_all"],
    "INDEX": [
        "BrsApiSyncService.sync_index",
        "brsapi_index (type=1, every minute)",
        "brsapi_index_farabours (type=2, every minute)",
        "brsapi_index_selected (type=3, every minute)",
    ],
    "NAV": ["BrsApiSyncService.sync_nav", "BrsApiSyncService.sync_nav_all", "on-demand"],
    "OPTION": ["BrsApiSyncService.sync_options", "brsapi_options"],
    "TRANSACTION": [
        "BrsApiSyncService.sync_transactions",
        "brsapi_transactions_all (daily chunked backfill)",
        "SyncAlertedSymbolsJob (every 2 minutes for active alerts)",
        "TradeService live fallback",
    ],
    "HISTORY_PRICE": ["BrsApiSyncService.sync_history_price", "brsapi_history_price_all"],
    "HISTORY_REALLEGAL": ["BrsApiSyncService.sync_history_real_legal", "brsapi_history_real_legal_all"],
    "CANDLESTICK": ["BrsApiSyncService.sync_candlesticks", "brsapi_candlesticks_all"],
    "SHAREHOLDER": ["BrsApiSyncService.sync_shareholders", "brsapi_shareholders_all"],
    "IME_FUTURES": ["BrsApiSyncService.sync_ime_futures", "brsapi_ime_futures"],
    "IME_OPTION": ["BrsApiSyncService.sync_ime_options", "brsapi_ime_options"],
    "IME_CERTIFICATE": ["BrsApiSyncService.sync_ime_certificates", "brsapi_ime_certificates"],
    "IME_FUND": ["BrsApiSyncService.sync_ime_funds", "brsapi_ime_funds"],
    "IME_PHYSICAL": ["BrsApiSyncService.sync_ime_physical", "brsapi_ime_physical"],
    "COMMODITY": ["BrsApiSyncService.sync_commodities", "brsapi_commodities"],
    "CRYPTOCURRENCY": ["BrsApiSyncService.sync_crypto", "brsapi_crypto"],
    "GOLD_CURRENCY": ["BrsApiSyncService.sync_gold_currency", "brsapi_gold_currency"],
    "GOLD_CURRENCY_PRO": [
        "deprecated/403; provider reports Gold_Currency_Pro.php removed",
    ],
    "GOLD_COIN": ["BrsApiSyncService.sync_gold_coin", "deprecated/404; use GOLD_CURRENCY"],
    "CURRENCY": ["BrsApiSyncService.sync_currency", "deprecated/404; use GOLD_CURRENCY"],
    "GOLD_COIN_HISTORY": ["BrsApiSyncService.sync_gold_coin_history", "brsapi_gold_coin_history"],
    "CURRENCY_HISTORY": ["BrsApiSyncService.sync_currency_history", "brsapi_currency_history"],
    "CODAL_ANNOUNCEMENT": ["BrsApiSyncService.sync_codal", "brsapi_codal"],
}

_SPECIAL_CONTRACTS: dict[str, dict[str, Any]] = {
    "ALL_SYMBOLS": {
        "provider_type_values": {
            "1": "سهام بورس و فرابورس، ETF و حق‌تقدم",
            "2": "بورس کالا (نمادهای موجود در TSETMC)",
            "3": "آتی",
            "4": "اوراق بدهی",
            "5": "تسهیلات مسکن",
        },
        "provider_fields": [
            "time", "l18", "l30", "isin", "id", "cs", "cs_id", "z", "bvol", "mv",
            "eps", "pe", "tmin", "tmax", "pmin", "pmax", "py", "pf", "pl", "plc", "plp",
            "pc", "pcc", "pcp", "tno", "tvol", "tval", "Buy_CountI", "Buy_CountN",
            "Sell_CountI", "Sell_CountN", "Buy_I_Volume", "Buy_N_Volume", "Sell_I_Volume",
            "Sell_N_Volume", "zd1..zd5", "qd1..qd5", "pd1..pd5", "zo1..zo5", "qo1..qo5",
            "po1..po5",
        ],
        "table": "brsapi_symbol_snapshots",
        "status": "active-batch-types-1-to-5",
    },
    "COMMODITY": {
        "provider_fields": [
            "date", "time", "time_unix", "symbol", "name", "price",
            "change_value", "change_percent", "unit",
        ],
        "coverage": "precious metals, base metals, energy; scheduled 24h",
    },
    "CODAL_ANNOUNCEMENT": {
        "provider_fields": [
            "tracing_no", "l18", "l30", "title", "code", "date_title",
            "date_send", "time_send", "date_publish", "time_publish",
            "link", "link_pdf", "link_excel", "link_attachment",
        ],
        "query_contract": {
            "required": ["key"],
            "optional": [
                "l18", "l30", "title", "date_start", "date_end",
                "date_field", "page",
            ],
            "date_fields": ["date_send", "date_publish", "date_title"],
            "page_size": 20,
            "free_daily_limit": 20,
        },
    },
    "GOLD_CURRENCY": {
        "parser": "GoldCurrencyParser.parse_gold/parse_currency/parse_crypto",
        "table": "brsapi_gold_coin_prices + brsapi_currency_prices + brsapi_crypto_prices",
        "status": "active-composite",
    },
    "GOLD_CURRENCY_PRO": {
        "parser": "GoldCurrencyProParser.parse_*",
        "table": "brsapi_gold_currency_pro_prices + history tables",
        "status": "removed-provider-403",
    },
    "GOLD_COIN": {"status": "deprecated-provider-404"},
    "CURRENCY": {"status": "deprecated-provider-404"},
}


def build_endpoint_inventory() -> list[dict[str, Any]]:
    """Return endpoint, parser, model, fields, and consumer evidence from code."""

    registry = BrsApiJobRegistry()
    jobs_by_name: dict[str, list[str]] = {name: [] for name in BrsApiEndpoints.all()}
    for job in BRsAPI_SYNC_JOBS:
        if job.endpoint_config is None:
            continue
        for name, endpoint in BrsApiEndpoints.all().items():
            if endpoint is job.endpoint_config:
                jobs_by_name[name].append(f"{job.name} ({'enabled' if job.enabled else 'disabled'})")

    rows: list[dict[str, Any]] = []
    for name, endpoint in sorted(BrsApiEndpoints.all().items()):
        parser = registry._get_parser(endpoint)
        model = registry._get_model(endpoint)
        row: dict[str, Any] = {
            "name": name,
            "path": endpoint.path,
            "category": endpoint.category.value,
            "required_params": list(endpoint.required_params),
            "optional_params": list(endpoint.optional_params),
            "parser": f"{parser.__module__}.{parser.__qualname__}",
            "table": model.__tablename__,
            "fields": list(model.__table__.columns.keys()),
            "jobs": jobs_by_name[name],
            "consumers": _SERVICE_CONSUMERS.get(name, []),
            "status": "active" if jobs_by_name[name] or name in _SERVICE_CONSUMERS else "unmapped",
        }
        row.update(_SPECIAL_CONTRACTS.get(name, {}))
        rows.append(row)
    return rows
