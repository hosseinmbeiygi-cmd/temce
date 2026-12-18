"""Known, referenced TSETMC public GET endpoints, not an official exhaustive inventory."""

from dataclasses import asdict, dataclass
from string import Formatter
from typing import Any

_CDN = "cdn.tsetmc.com"
_LEGACY = "service.tsetmc.com"


@dataclass(frozen=True, slots=True)
class PublicEndpoint:
    id: str
    family: str
    host: str
    path_template: str
    parameters: tuple[str, ...] = ()
    query_parameters: tuple[tuple[str, str], ...] = ()
    method: str = "GET"
    evidence: str = "existing_reference"
    archive_support: str = "not_verified"
    ingestion_support: str = "not_verified"
    reference: str = "services/tsetmc_client.py"


def _cdn(
    endpoint_id: str,
    family: str,
    path: str,
    *,
    query: tuple[tuple[str, str], ...] = (),
    evidence: str = "existing_reference",
    archive: str = "not_verified",
    ingest: str = "not_verified",
    reference: str = "services/tsetmc_client.py",
) -> PublicEndpoint:
    return PublicEndpoint(
        endpoint_id,
        family,
        _CDN,
        "/api" + path,
        tuple(field for _, field, _, _ in Formatter().parse(path) if field is not None),
        query,
        evidence=evidence,
        archive_support=archive,
        ingestion_support=ingest,
        reference=reference,
    )


PUBLIC_ENDPOINTS: tuple[PublicEndpoint, ...] = (
    _cdn("instrument_list", "instrument", "/Instrument/GetInstrumentList"),
    _cdn("search_instruments", "instrument", "/Instrument/GetInstrumentSearch/{query}"),
    _cdn("instrument_info", "instrument", "/Instrument/GetInstrumentInfo/{ins_code}"),
    _cdn("instrument_identity", "instrument", "/Instrument/GetInstrumentIdentity/{ins_code}"),
    _cdn(
        "closing_price_info",
        "price",
        "/ClosingPrice/GetClosingPriceInfo/{ins_code}",
        ingest="observed_snapshot_adapter",
        reference="services/tsetmc_client.py; services/focus_official_provider.py",
    ),
    _cdn("closing_price_history", "price", "/ClosingPrice/GetClosingPriceHistory/{ins_code}"),
    _cdn("closing_price_daily", "price", "/ClosingPrice/GetClosingPriceDaily/{ins_code}/{date}"),
    _cdn(
        "closing_price_daily_list",
        "price",
        "/ClosingPrice/GetClosingPriceDailyList/{ins_code}/{top}",
        evidence="observed_representative",
        archive="known_pipeline",
        ingest="verified_history_pipeline",
        reference="services/tsetmc_client.py; scripts/backfill_official_daily_gaps_20261208.py",
    ),
    _cdn("market_data", "market", "/MarketData/MarketData"),
    _cdn("market_watch", "market", "/ClosingPrice/GetMarketWatch"),
    _cdn(
        "market_map",
        "market",
        "/ClosingPrice/GetMarketMap",
        query=(("market", "0"), ("size", "1920"), ("sector", "0"), ("typeSelected", "0"), ("hEven", "0")),
    ),
    _cdn("instrument_statistic", "market", "/MarketData/GetInstrumentStatistic/{ins_code}"),
    _cdn("order_book", "order_book", "/BestLimits/{ins_code}/0"),
    _cdn("trades", "trade", "/Trade/GetTrade/{ins_code}"),
    _cdn("trades_intraday", "trade", "/Trade/GetTradeIntraDay/{ins_code}"),
    _cdn(
        "trade_history",
        "trade",
        "/Trade/GetTradeHistory/{ins_code}/{date}/{grouped}",
        evidence="observed_representative",
        archive="known_pipeline",
        ingest="intraday_write_blocked",
        reference="services/tsetmc_client.py; scripts/backfill_tsetmc_intraday_gaps.py",
    ),
    _cdn("client_type", "client_type", "/ClientType/GetClientType/{ins_code}/true/0"),
    _cdn("client_type_history", "client_type", "/ClientType/GetClientTypeHistory/{ins_code}"),
    _cdn("shareholders", "shareholder", "/Shareholder/GetInstrumentShareHolderLast/{ins_code}"),
    _cdn("instrument_calendar", "calendar", "/ClosingPrice/GetInstrumentCalendar/{ins_code}"),
    _cdn(
        "instruments_history_in_day",
        "market",
        "/ClosingPrice/GetInstrmentsHistoryInDay/{date}",
        evidence="observed_representative",
        archive="known_pipeline",
        reference="scripts/backfill_tsetmc_intraday_gaps.py; scripts/audit_tsetmc_coverage.py",
    ),
    _cdn(
        "index_b2_history",
        "index",
        "/Index/GetIndexB2History/{ins_code}",
        reference="scripts/backfill_tsetmc_intraday_gaps.py",
    ),
    PublicEndpoint(
        "legacy_instrument_catalog",
        "instrument",
        _LEGACY,
        "/tsev2/data/TseClient2.aspx",
        query_parameters=(("t", "Instrument"),),
        evidence="observed_representative",
        archive_support="known_pipeline",
        reference="scripts/materialize_tsetmc_daily_pilot.py",
    ),
)


def catalog_response() -> dict[str, Any]:
    """Return fresh passive metadata; this does not probe nor start a worker."""
    return {
        "scope": "known_public_tsetmc_references",
        "exhaustive": False,
        "endpoint_count": len(PUBLIC_ENDPOINTS),
        "endpoints": [asdict(endpoint) for endpoint in PUBLIC_ENDPOINTS],
    }
