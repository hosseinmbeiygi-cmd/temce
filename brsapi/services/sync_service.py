"""
BrsApi Sync Service
===================

Orchestrates the full data-fetch pipeline:
1. Call the BrsApi endpoint (via ``BrsApiClient``)
2. Parse the response (via parser classes)
3. Store parsed records in the database (via repositories)
4. Log the sync operation (via ``SyncLogRepository``)
5. Optionally store raw payloads for audit

Supports dedup: skips re-fetching if a recent sync already exists.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from datetime import date as datetime_date
from logging import getLogger
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from brsapi.client import BrsApiClient, BrsApiResponse, get_client
from brsapi.config import (
    ALL_SYMBOLS_MARKET_TYPES,
    BrsApiEndpoints,
    EndpointConfig,
)
from brsapi.config import (
    settings as brsapi_settings,
)
from brsapi.models import (
    CandlestickModel,
    CodalAnnouncementModel,
    CommodityPriceModel,
    CryptoPriceModel,
    CurrencyPriceModel,
    GoldCoinHistoryModel,
    GoldCoinPriceModel,
    GoldCurrencyProDailyHistoryModel,
    GoldCurrencyProHistory24hModel,
    GoldCurrencyProPriceModel,
    HistoricalDailyModel,
    HistoricalRealLegalModel,
    ImeCertificateModel,
    ImeFundModel,
    ImeFutureModel,
    ImeOptionModel,
    ImePhysicalTradeModel,
    IndexValueModel,
    IntradayTradeModel,
    NavRecordModel,
    OptionSnapshotModel,
    ShareholderRecordModel,
    SymbolDetailModel,
    SymbolSnapshotModel,
)
from brsapi.models.tsetmc import build_intraday_source_key
from brsapi.parsers import (
    CodalParser,
    CommodityParser,
    CryptoParser,
    CurrencyParser,
    GoldCoinParser,
    GoldCurrencyParser,
    GoldCurrencyProParser,
    ImeParser,
    TsetmcParser,
)
from brsapi.providers.iran_rates import IranRatesProvider
from brsapi.repositories import (
    BulkUpsertRepository,
    RawPayloadRepository,
    SyncLogRepository,
)
from brsapi.sync_report import SyncReport as SyncReport
from core.time import now_tehran, today_jalali_tehran
from services.instrument_master_sync import (
    attach_existing_canonical_refs,
    resolve_unique_instrument_refs,
)

logger = getLogger(__name__)


def all_symbols_batch_params() -> list[dict[str, str]]:
    """Return the configured, de-duplicated five-group AllSymbols requests."""
    raw_types = getattr(brsapi_settings, "all_symbols_request_types", "")
    configured = [item.strip() for item in raw_types.split(",") if item.strip()]
    allowed = set(ALL_SYMBOLS_MARKET_TYPES)
    selected = [item for item in configured if item in allowed]
    if not selected:
        selected = list(ALL_SYMBOLS_MARKET_TYPES)
    return [{"type": item} for item in dict.fromkeys(selected)]


def tag_all_symbols_records(
    records: list[dict[str, Any]], symbol_type: str
) -> list[dict[str, Any]]:
    """Attach the provider's AllSymbols type without mutating parser output."""
    return [{**record, "all_symbols_type": symbol_type} for record in records]


def _to_jalali_date(value: str | None) -> str | None:
    """Convert a Gregorian ``YYYY-MM-DD`` date to Jalali (Shamsi) format.

    BrsApi TSETMC endpoints (e.g. ``/Tsetmc/Transaction.php``) expect the
    ``date`` parameter in the Persian calendar (e.g. ``1404-02-22``), NOT the
    Gregorian one. This helper:

    - Returns already-Jalali dates untouched (year 1200–1500 is treated as Jalali).
    - Converts Gregorian dates via ``jdatetime``.
    - Returns the (stripped) input unchanged when the value is unparseable.

    Example:
        _to_jalali_date("2026-08-04")  → "1405-05-13"
        _to_jalali_date("1404-02-22")  → "1404-02-22"
    """
    if not value:
        return value
    v = value.strip()
    if not v:
        return v
    # Jalali (Shamsi) years are 1200–1500 (currently 1405); Gregorian here are 20xx.
    # Only treat full YYYY-MM-DD values as Jalali to avoid passing garbage through.
    if len(v) == 10 and v[:4].isdigit() and 1200 <= int(v[:4]) <= 1500:
        return v
    try:
        from datetime import datetime

        import jdatetime

        gdate = datetime.strptime(v, "%Y-%m-%d").date()
        return jdatetime.date.fromgregorian(date=gdate).strftime("%Y-%m-%d")
    except Exception:
        logger.warning("Could not convert date %r to Jalali; passing through", value)
        return value


# Cover BOTH digit sets Codal occasionally returns: Persian (۰-۹, U+06F0-06F9)
# and Arabic-Indic (٠-٩, U+0660-0669).
_DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

CODAL_DATE_FIELDS = frozenset({"date_send", "date_publish", "date_title"})


def _normalize_codal_date(value: str | None) -> str:
    """Normalize a Codal date string to ``YYYY-MM-DD`` for comparison.

    The Codal API returns dates with Persian digits and slashes
    (e.g. ``۱۴۰۵/۰۵/۰۳``). This converts them to plain ``1405-05-03`` so
    string comparison works. Unparseable values become "".
    """
    if not value:
        return ""
    v = str(value).strip().translate(_DIGIT_TRANS)
    v = v.replace("/", "-")
    return v


def validate_codal_query(
    *,
    date_start: str | None = None,
    date_end: str | None = None,
    date_field: str | None = None,
    page: int | str = 1,
) -> dict[str, str | int]:
    """Validate and canonicalize the v2 Codal query contract.

    BrsApi requires Jalali ``YYYY-MM-DD`` dates, one of three date fields and
    a positive page number. Invalid input is rejected before spending quota.
    """
    if isinstance(page, bool) or not isinstance(page, (int, str)):
        raise ValueError("page must be an integer greater than zero")
    try:
        page_number = int(page)
    except (TypeError, ValueError) as exc:
        raise ValueError("page must be an integer greater than zero") from exc
    if page_number <= 0:
        raise ValueError("page must be greater than zero")

    result: dict[str, str | int] = {"page": page_number}
    for key, value in (("date_start", date_start), ("date_end", date_end)):
        if value is None or not str(value).strip():
            continue
        canonical = _normalize_codal_date(str(value))
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", canonical):
            raise ValueError(f"{key} must use Jalali YYYY-MM-DD")
        import jdatetime

        try:
            year, month, day = map(int, canonical.split("-"))
            if year < 1200 or year >= 1600:
                raise ValueError("not a supported Jalali year")
            jdatetime.date(year, month, day)
        except ValueError as exc:
            raise ValueError(f"{key} must be a valid Jalali date") from exc
        result[key] = canonical

    if date_field is not None:
        if date_field not in CODAL_DATE_FIELDS:
            raise ValueError("date_field must be one of date_send, date_publish, date_title")
        result["date_field"] = date_field

    start = result.get("date_start")
    end = result.get("date_end")
    if isinstance(start, str) and isinstance(end, str) and end < start:
        raise ValueError("date_end cannot be earlier than date_start")
    return result


_PERSIAN_TRANS = str.maketrans(
    {
        # Arabic yeh (U+064A) → Persian yeh (U+06CC)
        "\u064a": "\u06cc",
        # Arabic kaf (U+0643) → Persian kaf (U+06A9)
        "\u0643": "\u06a9",
    }
)


def _normalize_persian(symbol: str) -> str:
    """Convert Arabic yeh/kaf to Persian so ``بيدار`` == ``بیدار``.

    The curated ``BRSAPI_ETF_SYMBOLS`` list was written with Arabic letters
    (ي/ك) while the DB / BrsApi return Persian letters (ی/ک). Comparing them
    raw would miss valid funds and waste API quota on bogus spellings.
    """
    return symbol.translate(_PERSIAN_TRANS)


def _dedupe_symbols(symbols: list[str]) -> list[str]:
    """Return a deduplicated list of non-empty, stripped symbols, preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in symbols:
        symbol = raw.strip() if raw else ""
        if symbol and symbol not in seen:
            seen.add(symbol)
            result.append(symbol)
    return result


#: TSETMC appends a digit to instruments that share an 18-char name
#: (``ابتکار`` / ``ابتکار2`` / ``اعتماد4``). The NAV endpoint only knows the
#: base name: ``ابتکار`` answers HTTP 200 while ``ابتکار2`` answers
#: ``HTTP 502 upstream_error`` ("پارامترهای نادرست"), which the client retries
#: 4× (~40s) before failing.
_TRAILING_DIGITS = re.compile(r"[0-9]+\s*$")


def canonical_nav_symbol(symbol: str, known: set[str]) -> str:
    """Map a TSETMC duplicate-name symbol onto its NAV symbol.

    Fund/ETF instruments whose 18-char name collides with another instrument
    get a numeric suffix from TSETMC (``ابتکار2``, ``آتیه ملت4``, ``آسا2``).
    The NAV source is keyed on the *base* name, so the suffixed twin is always
    a guaranteed failure.

    Measured against the live DB + BrsApi on 1405-06-23:

    * 232 of the 577 fund-sector snapshot symbols carry a trailing digit
      (171 × ``2``, 60 × ``4``, 1 × ``1``);
    * 229 of those 232 resolve to a base symbol with an *identical* fund name
      (the other two, ``پالایش2``/``پالایش4``, are the ``سهام``/``بخشی`` unit
      classes of the same ``صندوق پالایشی یکم``), i.e. they are name-collision
      twins rather than different funds;
    * none of the 323 symbols already stored in ``brsapi_nav_records`` has a
      trailing digit;
    * probing the endpoint: ``ابتکار``/``آسا``/``آتیه ملت`` → HTTP 200 with
      real payloads, while ``ابتکار2``/``آسا2``/``آتیه ملت4`` → HTTP 502.

    The base is only used when it is itself in ``known`` (the symbols of the
    current batch), so a symbol is never invented: ``آتی1`` has no plain row in
    the DB and is therefore fetched (and fails) as-is.
    """
    if not symbol:
        return symbol
    stripped = _TRAILING_DIGITS.sub("", symbol).strip()
    if stripped and stripped != symbol and stripped in known:
        return stripped
    return symbol


# ── Fund-sector classification ───────────────────
#
# ``BRSAPI_ETF_SYMBOLS`` covers the curated ETFs, but snapshot sectors also
# contain words such as «صندوق» (fund) that must not all be treated as tradable
# funds. Insurance/pension sectors («بیمه و صندوق بازنشستگی» or «صندوق
# بازنشستگی تکمیلی») contain «صندوق» yet are not funds and always fail the NAV
# endpoint. Keep the classification in Python so the DB query and the offline
# simulation share the exact same rule.
FUND_SECTOR_MARKERS = ("\u0635\u0646\u062f\u0648\u0642", "fund", "etf")
NON_FUND_SECTOR_MARKERS = ("\u0628\u06cc\u0645\u0647", "\u0628\u0627\u0632\u0646\u0634\u0633\u062a\u06af\u06cc")


def is_fund_sector(sector: str | None) -> bool:
    """Return ``True`` only for sectors that denote a tradable fund/ETF.

    A sector qualifies when it contains one of :data:`FUND_SECTOR_MARKERS`
    (``صندوق``/``fund``/``etf``) and none of the
    :data:`NON_FUND_SECTOR_MARKERS` that describe insurance-pension products.
    """
    if not sector:
        return False
    lowered = sector.lower()
    if any(marker in lowered for marker in NON_FUND_SECTOR_MARKERS):
        return False
    return any(marker in lowered for marker in FUND_SECTOR_MARKERS)


def fund_sector_sql_condition(sector_column: Any) -> Any:
    """Build the SQLAlchemy condition matching :func:`is_fund_sector`."""
    from sqlalchemy import func

    lowered = func.lower(sector_column)
    matches_fund = (
        (sector_column.ilike("%\u0635\u0646\u062f\u0648\u0642%"))
        | lowered.like("%fund%")
        | lowered.like("%etf%")
    )
    excludes_non_fund: Any = None
    for marker in NON_FUND_SECTOR_MARKERS:
        condition = lowered.notilike(f"%{marker}%")
        excludes_non_fund = condition if excludes_non_fund is None else excludes_non_fund & condition
    return matches_fund & excludes_non_fund


# ──────────────────────────────────────────────
#  Sync Report
# ──────────────────────────────────────────────


# Machine-readable classification of why a sync produced (or did not produce)
# rows. ``success`` alone cannot separate "provider answered with nothing" from
# "we could not read the answer", which is exactly the confusion that reported
# blocked sources as healthy zero-row syncs.
SyncOutcome = Literal[
    "success",
    "empty",
    "skipped",
    "parse_error",
    "malformed",
    "provider_blocked",
    "timeout",
    "source_error",
    "storage_error",
    "unknown",
]


# Failure codes carried by ``Result.error_code`` mapped onto the sync outcome
# taxonomy. Classification reads the code, never the message text: prose can be
# reworded without silently downgrading every failure to ``source_error``.
_FETCH_OUTCOME_BY_CODE: dict[str, SyncOutcome] = {
    "malformed": "malformed",
    "provider_blocked": "provider_blocked",
    "quota_exhausted": "provider_blocked",
    "budget_soft_limit": "provider_blocked",
    "timeout": "timeout",
    "circuit_open": "provider_blocked",
}


def _fetch_outcome(result: Any) -> SyncOutcome:
    """Map a failed fetch ``Result`` onto a :data:`SyncOutcome` via its code."""
    code = getattr(result, "error_code", None) or ""
    return _FETCH_OUTCOME_BY_CODE.get(code, "source_error")


def _parse_error_message(exc: Exception) -> str:
    """Render a parser failure with its structured code, e.g. ``[unexpected_shape]``."""
    code = getattr(exc, "code", None)
    return f"ParseError[{code}]: {exc}" if code else f"ParseError: {exc}"


def _naive_utc(value: datetime | None) -> datetime | None:
    """Normalise a receive time to the naive-UTC, second-truncated DB form."""
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value.replace(microsecond=0)


def _utc_stamp(value: datetime) -> datetime:
    """Make a UTC wall clock explicit for a TIMESTAMPTZ column.

    asyncpg reads a naive ``datetime`` bound to ``timestamptz`` as the *host's*
    local time, which moved every stored instant by the host's UTC offset. The
    producers of ``brsapi_symbol_snapshots.fetched_at`` write a naive UTC wall
    clock (``TsetmcParser.parse_all_symbols`` and ``_naive_utc`` above), so the
    UTC offset is attached here instead of being guessed by the driver.

    An already-aware value is returned untouched, so its instant is preserved.
    Never call ``astimezone()`` on a naive value - that is the local-time guess
    this function exists to avoid.
    """
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


# ──────────────────────────────────────────────
#  Sync Service
# ──────────────────────────────────────────────


# Delay between categories inside sync_all() to avoid rate-limit bursts. Tests
# set this to 0 so a full pass does not sleep ~20s.
SYNC_ALL_INTER_OP_DELAY_SECONDS: float = 2.0
# WS1: maximum wall-clock seconds a single sync_all() operation may take before
# it is cancelled. A hanging BrsApi fetch (network stall, slow provider) would
# otherwise block all 11 operations indefinitely. 180s is generous for the
# largest endpoints (AllSymbols, Options); tests override this to 0.1.
SYNC_OP_TIMEOUT_SECONDS: float = 180.0


class BrsApiSyncService:
    """
    High-level sync orchestrator.

    Usage::

        service = BrsApiSyncService(client, session)
        report = await service.sync_all_symbols()
        report = await service.sync_index()
        report = await service.sync_commodities()

        # Or sync everything
        reports = await service.sync_all()
    """

    def __init__(
        self,
        client: BrsApiClient | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        self._client = client
        self._session = session
        self._sync_log: SyncLogRepository | None = None
        self._raw_payload: RawPayloadRepository | None = None

    # ── Lazy deps ──────────────────────────────────

    async def _ensure_client(self) -> BrsApiClient:
        if self._client is None:
            self._client = await get_client()
        return self._client

    def _ensure_repos(self, session: AsyncSession) -> tuple[SyncLogRepository, RawPayloadRepository]:
        if self._sync_log is None or self._sync_log.session is not session:
            self._sync_log = SyncLogRepository(session)
        if self._raw_payload is None or self._raw_payload.session is not session:
            self._raw_payload = RawPayloadRepository(session)
        return self._sync_log, self._raw_payload

    async def _attach_existing_master_ids(
        self,
        session: AsyncSession,
        records: list[dict[str, Any]],
    ) -> None:
        """Resolve snapshot rows to known canonical identities by exact ID only."""

        provider_ids = {
            str(record.get("ins_id")).strip()
            for record in records
            if isinstance(record, dict) and str(record.get("ins_id") or "").strip()
        }
        if not provider_ids:
            return

        try:
            from models.instrument_master import InstrumentMasterModel

            statement = select(
                InstrumentMasterModel.id,
                InstrumentMasterModel.brsapi_id,
            ).where(
                or_(
                    InstrumentMasterModel.id.in_(provider_ids),
                    InstrumentMasterModel.brsapi_id.in_(provider_ids),
                )
            )
            result = await session.execute(statement)
            master_rows = result.mappings().all()
        except Exception as exc:  # noqa: BLE001 — identity enrichment is fail-closed
            logger.warning(
                "Canonical instrument lookup skipped for snapshot batch (%s)",
                type(exc).__name__,
            )
            return

        attach_existing_canonical_refs(records, master_rows)

    # ── Generic sync ───────────────────────────────

    async def sync(
        self,
        endpoint: EndpointConfig,
        parser: Callable[[Any], Any],
        model_class: type,
        params: dict[str, str] | None = None,
        category_override: str | None = None,
        batch_size: int = 500,
        dedup_seconds: int = 0,          # 0 = always fetch
        truncate_first: bool = False,     # True for full-refresh endpoints
        replace_filter: dict[str, Any] | None = None,  # scope a refresh to e.g. one symbol
        on_conflict_update: bool | None = None,
        conflict_target: list[str] | None = None,
        session: AsyncSession | None = None,
        prefetched_result: Any | None = None,
    ) -> SyncReport:
        """
        Generic sync pipeline.

        1. Check dedup (skip if recently synced)
        2. Fetch from API
        3. Parse response
        4. Store in DB
        5. Log result
        """
        start = time.monotonic()
        client = await self._ensure_client()
        sess = session or self._session

        if sess is None:
            raise RuntimeError("BrsApiSyncService: no session available")

        nav_endpoint = endpoint.path.casefold() == BrsApiEndpoints.NAV.path.casefold()
        if nav_endpoint:
            from brsapi.nav_policy import fund_nav_symbol

            if not await fund_nav_symbol(sess, (params or {}).get("l18", "")):
                return SyncReport(
                    endpoint=endpoint.path, success=True, skipped=True,
                    outcome="not_applicable", error="NAV requires a confirmed fund symbol",
                )

        sync_log, raw_payload = self._ensure_repos(sess)

        # 1. Dedup check — scope the lookup to the exact params so per-symbol
        #    calls are deduped independently instead of blocking each other.
        if dedup_seconds > 0:
            needs = await sync_log.needs_sync(endpoint.path, dedup_seconds, params=params)
            if not needs:
                elapsed_ms = (time.monotonic() - start) * 1000
                logger.debug("Skipped %s (recent sync exists)", endpoint.path)
                return SyncReport(
                    endpoint=endpoint.path,
                    success=True,
                    outcome="skipped",
                    skipped=True,
                    duration_ms=elapsed_ms,
                )

        # 2. Fetch
        result = (
            prefetched_result
            if prefetched_result is not None
            else await client.fetch(
                endpoint, params=params, category_override=category_override,
                **({"nav_session": sess} if nav_endpoint else {}),
            )
        )
        if not result.success:
            elapsed_ms = (time.monotonic() - start) * 1000
            if (
                nav_endpoint
                and getattr(result, "error_code", None) == "nav_no_data"
            ):
                await sync_log.record(
                    endpoint=endpoint.path,
                    category=category_override or endpoint.category.value,
                    status="success",
                    items_count=0,
                    duration_ms=elapsed_ms,
                    params=params,
                    error_message=result.error,
                    outcome="empty",
                )
                await sess.commit()
                return SyncReport(
                    endpoint=endpoint.path,
                    success=True,
                    outcome="empty",
                    items_count=0,
                    error=result.error,
                    duration_ms=elapsed_ms,
                )
            outcome = _fetch_outcome(result)
            gap_symbol = (params or {}).get("l18") or (params or {}).get("symbol")
            if gap_symbol:
                try:
                    from services.data_gap_store import record_open_gap

                    await record_open_gap(
                        sess,
                        gap_symbol,
                        result.error or outcome,
                        source=endpoint.path,
                        # ``data_gaps.detected_at`` is TIMESTAMP WITHOUT TIME
                        # ZONE in the current legacy schema.  Store the UTC
                        # wall-clock value explicitly so asyncpg does not
                        # reject an aware datetime on provider failures.
                        detected_at=_naive_utc(datetime.now(UTC)),
                    )
                except Exception:  # noqa: BLE001 — gap persistence must not hide source failure
                    await sess.rollback()
                    logger.warning(
                        "Could not persist data gap for %s; source failure remains fail-closed",
                        gap_symbol,
                        exc_info=True,
                    )
            await sync_log.record(
                endpoint=endpoint.path,
                category=category_override or endpoint.category.value,
                status="error",
                error_message=result.error,
                duration_ms=elapsed_ms,
                params=params,
                outcome=outcome,
            )
            await sess.commit()
            return SyncReport(
                endpoint=endpoint.path,
                success=False,
                outcome=outcome,
                error=result.error,
                duration_ms=elapsed_ms,
            )

        brs_resp: BrsApiResponse = result.value

        if brs_resp.is_empty:
            elapsed_ms = (time.monotonic() - start) * 1000
            await sync_log.record(
                endpoint=endpoint.path,
                category=category_override or endpoint.category.value,
                status="success",
                items_count=0,
                duration_ms=elapsed_ms,
                params=params,
                outcome="empty",
            )
            await sess.commit()
            return SyncReport(
                endpoint=endpoint.path,
                success=True,
                outcome="empty",
                items_count=0,
                duration_ms=elapsed_ms,
            )

        # 3. Parse (support both sync and async parsers)
        try:
            parsed = parser(brs_resp.data)
            if asyncio.iscoroutine(parsed):
                parsed = await parsed
        except Exception as exc:
            elapsed_ms = (time.monotonic() - start) * 1000
            logger.exception("Parse error for %s", endpoint.path)
            error_message = _parse_error_message(exc)
            await sync_log.record(
                endpoint=endpoint.path,
                category=category_override or endpoint.category.value,
                status="error",
                error_message=error_message,
                duration_ms=elapsed_ms,
                params=params,
                outcome="parse_error",
            )
            await sess.commit()
            return SyncReport(
                endpoint=endpoint.path,
                success=False,
                outcome="parse_error",
                error=error_message,
                duration_ms=elapsed_ms,
            )

        # Normalise to list. Single-record parsers (``parse_nav``,
        # ``parse_symbol_detail``) are typed ``dict | None`` and return ``None``
        # when the provider answered without a row to store: a valid no-op, not
        # a shape failure (those raise ``BrsApiParseError``).
        records: list[dict[str, Any]]
        if parsed is None:
            records = []
        elif isinstance(parsed, dict):
            records = [parsed] if parsed else []
        elif isinstance(parsed, list):
            records = parsed
        else:
            # A parser that returns anything else did not understand the
            # payload. Folding it into ``records = []`` would record a
            # successful sync with ``items_count=0`` for a response we could
            # not read at all.
            elapsed_ms = (time.monotonic() - start) * 1000
            error = (
                "ParseError[unexpected_shape]: "
                f"unexpected parser result type {type(parsed).__name__}"
            )
            logger.error("Parse error for %s: %s", endpoint.path, error)
            await sync_log.record(
                endpoint=endpoint.path,
                category=category_override or endpoint.category.value,
                status="error",
                error_message=error,
                duration_ms=elapsed_ms,
                params=params,
                outcome="parse_error",
            )
            await sess.commit()
            return SyncReport(
                endpoint=endpoint.path,
                success=False,
                outcome="parse_error",
                error=error,
                duration_ms=elapsed_ms,
            )

        if not records:
            elapsed_ms = (time.monotonic() - start) * 1000
            await sync_log.record(
                endpoint=endpoint.path,
                category=category_override or endpoint.category.value,
                status="success",
                items_count=0,
                duration_ms=elapsed_ms,
                params=params,
                outcome="empty",
            )
            await sess.commit()
            return SyncReport(
                endpoint=endpoint.path,
                success=True,
                outcome="empty",
                items_count=0,
                duration_ms=elapsed_ms,
            )

        # Stamp rows with the actual receive time of this response (naive UTC,
        # second-truncated) instead of a per-parser ``now()``: a retry or a slow
        # parse must not shift the (symbol, fetched_at) dedup key.
        is_snapshot = model_class is SymbolSnapshotModel
        received_at = _naive_utc(getattr(brs_resp, "received_at", None))
        if received_at is not None:
            # Some models store fetched_at as String(30) (most tables); others
            # use DateTime (SymbolSnapshotModel, IndexValueModel, SymbolDetailModel).
            # Preserve whichever type the parser already chose so asyncpg doesn't
            # reject a datetime where it expects str, or vice-versa.
            received_at_str = received_at.strftime("%Y-%m-%d %H:%M:%S")
            for rec in records:
                if isinstance(rec, dict) and "fetched_at" in rec:
                    orig = rec["fetched_at"]
                    rec["fetched_at"] = received_at_str if isinstance(orig, str) else received_at

        if is_snapshot:
            # brsapi_symbol_snapshots.fetched_at is TIMESTAMPTZ (migration 0133),
            # so its stamp must carry the UTC offset. Strings are left alone (the
            # column rejects them) and other models keep their own convention.
            for rec in records:
                if isinstance(rec, dict):
                    stamp = rec.get("fetched_at")
                    if isinstance(stamp, datetime):
                        rec["fetched_at"] = _utc_stamp(stamp)
        # All provider-backed rows that carry ``ins_id`` and expose the
        # canonical scope column must use the same exact-ID lookup.  Limiting
        # this to snapshots left historical, option, transaction, detail, and
        # shareholder rows with NULL links even when their provider id was
        # already present. Models without an instrument scope (for example
        # aggregate index rows) are intentionally left untouched.
        model_table = getattr(model_class, "__table__", None)
        has_instrument_scope = bool(
            model_table is not None and "instrument_id" in model_table.c
        )
        has_provider_ids = any(
            isinstance(record, dict) and str(record.get("ins_id") or "").strip()
            for record in records
        )
        if has_instrument_scope and has_provider_ids:
            await self._attach_existing_master_ids(sess, records)

        # 4. Store
        repo = BulkUpsertRepository(sess, model_class)

        # Snapshots carry the (symbol, fetched_at) unique constraint — refresh
        # on conflict instead of silently appending a duplicate row. Other
        # endpoints may provide their own natural key, such as (symbol,date).
        if on_conflict_update is None:
            on_conflict_update = is_snapshot
        if on_conflict_update and conflict_target is None and is_snapshot:
            conflict_target = ["symbol", "fetched_at"]
        if conflict_target is not None and not on_conflict_update:
            raise ValueError("conflict_target requires on_conflict_update=True")

        # A scoped replace must be explicit and non-empty. Multiple keys are
        # matched with AND by delete_where_all; an empty filter must never
        # silently fall back to a table-wide TRUNCATE.
        if replace_filter is not None:
            if not truncate_first:
                raise ValueError("replace_filter requires truncate_first=True")
            if not replace_filter:
                raise ValueError("replace_filter must contain at least one column/value pair")

        try:
            if truncate_first:
                if replace_filter is not None:
                    # Scope the refresh: only rows matching the filter are
                    # replaced. TRUNCATE would wipe unrelated symbols/sections.
                    await repo.delete_where_all(replace_filter)
                else:
                    await repo.truncate()

            # Batch insert
            total = 0
            for i in range(0, len(records), batch_size):
                batch = records[i:i + batch_size]
                inserted = await repo.bulk_insert(
                    batch,
                    on_conflict_update=on_conflict_update,
                    conflict_target=conflict_target,
                )
                total += inserted

            await sess.commit()

            # A committed snapshot cycle makes every aggregate built from the
            # previous cycle stale. Invalidate right here so scheduled jobs
            # (which call sync_all_symbols directly, not sync_all) also drop
            # the in-process cache instead of waiting for the 300s TTL.
            if model_class is SymbolSnapshotModel:
                try:
                    from core.agg_invalidation import new_agg_token, publish_agg_token

                    await publish_agg_token(new_agg_token())
                except Exception:  # noqa: BLE001 — cache invalidation must not fail a sync
                    logger.exception("Market aggregate cache invalidation failed")

        except Exception as exc:
            await sess.rollback()
            elapsed_ms = (time.monotonic() - start) * 1000
            logger.exception("DB insert error for %s", endpoint.path)
            await sync_log.record(
                endpoint=endpoint.path,
                category=category_override or endpoint.category.value,
                status="error",
                # The transaction is rolled back, so nothing was persisted.
                error_message=f"DBError after {len(records)} attempted rows (rolled back): {exc}",
                items_count=0,
                duration_ms=elapsed_ms,
                params=params,
                outcome="storage_error",
            )
            await sess.commit()
            return SyncReport(
                endpoint=endpoint.path,
                success=False,
                outcome="storage_error",
                error=f"DBError: {exc}",
                duration_ms=elapsed_ms,
            )

        # 5. Raw payload (optional)
        if brs_resp.raw_bytes is not None:
            try:
                await raw_payload.store(
                    endpoint=endpoint.path,
                    payload=brs_resp.raw_bytes.decode("utf-8", errors="replace"),
                    status_code=brs_resp.status_code,
                    params=params,
                    receive_time=received_at,
                )
                await sess.flush()
            except Exception:
                logger.warning("Failed to store raw payload for %s", endpoint.path, exc_info=True)

        elapsed_ms = (time.monotonic() - start) * 1000
        await sync_log.record(
            endpoint=endpoint.path,
            category=category_override or endpoint.category.value,
            status="success",
            items_count=total,
            duration_ms=elapsed_ms,
            params=params,
            outcome="success",
        )
        await sess.commit()

        logger.info("Synced %s → %d records in %.0fms", endpoint.path, total, elapsed_ms)
        return SyncReport(
            endpoint=endpoint.path,
            success=True,
            outcome="success",
            items_count=total,
            duration_ms=elapsed_ms,
        )

    # ── Convenience sync methods ──────────────────

    async def sync_all_symbols(
        self, session: AsyncSession, symbol_type: str = "1"
    ) -> SyncReport:
        """Sync all TSETMC symbols (AllSymbols)."""
        return await self.sync(
            endpoint=BrsApiEndpoints.ALL_SYMBOLS,
            parser=TsetmcParser.parse_all_symbols,
            model_class=SymbolSnapshotModel,
            params={"type": symbol_type},
            dedup_seconds=30,
            truncate_first=False,  # upsert — don't destroy existing data
            session=session,
        )

    async def sync_all_symbols_by_types(
        self, session: AsyncSession, symbol_types: tuple[str, ...] | None = None
    ) -> list[SyncReport]:
        """Fetch AllSymbols groups concurrently, then persist them safely.

        The five HTTP calls are concurrent, while database writes use the
        caller's single session sequentially. This avoids unsafe concurrent
        use of one ``AsyncSession`` and still makes the provider round-trip a
        single batch. Each row retains its source ``type`` for audit/querying.
        """
        selected = tuple(symbol_types or tuple(p["type"] for p in all_symbols_batch_params()))
        selected = tuple(item for item in selected if item in ALL_SYMBOLS_MARKET_TYPES)
        if not selected:
            selected = ALL_SYMBOLS_MARKET_TYPES

        client = await self._ensure_client()
        endpoint = BrsApiEndpoints.ALL_SYMBOLS
        fetched = await asyncio.gather(
            *(
                client.fetch(endpoint, params={"type": symbol_type})
                for symbol_type in dict.fromkeys(selected)
            ),
            return_exceptions=True,
        )

        reports: list[SyncReport] = []
        for symbol_type, result in zip(dict.fromkeys(selected), fetched, strict=True):
            if isinstance(result, Exception):
                reports.append(
                    SyncReport(
                        endpoint=endpoint.path,
                        success=False,
                        outcome="source_error",
                        error=f"type={symbol_type}: {type(result).__name__}: {result}",
                    )
                )
                continue

            def parser(data: Any, t: str = symbol_type) -> list[dict[str, Any]]:
                return tag_all_symbols_records(TsetmcParser.parse_all_symbols(data), t)
            reports.append(
                await self.sync(
                    endpoint=endpoint,
                    parser=parser,
                    model_class=SymbolSnapshotModel,
                    params={"type": symbol_type},
                    session=session,
                    prefetched_result=result,
                )
            )
        return reports

    async def sync_index(
        self, session: AsyncSession, index_type: str = "1"
    ) -> SyncReport:
        """Sync market index values."""
        return await self.sync(
            endpoint=BrsApiEndpoints.INDEX,
            parser=TsetmcParser.parse_index,
            model_class=IndexValueModel,
            params={"type": index_type},
            dedup_seconds=30,
            session=session,
        )

    async def sync_commodities(self, session: AsyncSession) -> SyncReport:
        """Sync global commodity prices."""
        return await self.sync(
            endpoint=BrsApiEndpoints.COMMODITY,
            parser=CommodityParser.parse,
            model_class=CommodityPriceModel,
            params=None,
            dedup_seconds=30,
            session=session,
        )

    async def sync_crypto(self, session: AsyncSession) -> SyncReport:
        """Sync cryptocurrency prices."""
        return await self.sync(
            endpoint=BrsApiEndpoints.CRYPTOCURRENCY,
            parser=CryptoParser.parse,
            model_class=CryptoPriceModel,
            params=None,
            dedup_seconds=30,
            session=session,
        )

    # ── NAV ─────────────────────────────────────────
    async def sync_nav(
        self,
        session: AsyncSession,
        symbol: str,
        *,
        force_refresh: bool = False,
    ) -> SyncReport:
        """Sync NAV for a given ETF symbol (idempotent per date).

        NAV is published at most once per day, so:
          - if we already hold today's NAV for this symbol we skip the API
            call entirely (the second daily run costs zero quota);
          - if the API returns a date we already stored (e.g. it still
            reports yesterday's NAV), the record is dropped instead of
            creating a duplicate row.
        """
        from sqlalchemy import select

        from brsapi.nav_policy import fund_nav_symbol, valid_nav_observation_sql

        symbol = symbol.strip()
        if not await fund_nav_symbol(session, symbol):
            return SyncReport(
                endpoint=BrsApiEndpoints.NAV.path, success=True, skipped=True,
                outcome="not_applicable", error="NAV requires a confirmed fund symbol",
            )

        today_jalali = today_jalali_tehran()
        try:
            has_today = (
                await session.execute(
                    select(NavRecordModel.id)
                    .where(
                        NavRecordModel.symbol == symbol,
                        NavRecordModel.date == today_jalali,
                        valid_nav_observation_sql(NavRecordModel.nav_issue, NavRecordModel.nav_redemption),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
        except SQLAlchemyError as exc:
            logger.warning(
                "NAV existence check failed for %s; continuing with the API call: %s",
                symbol,
                exc,
            )
            has_today = None
        if has_today is not None and not force_refresh:
            return SyncReport(
                endpoint=BrsApiEndpoints.NAV.path,
                success=True,
                items_count=0,
                skipped=True,
            )

        ins_id = await self._lookup_ins_id(session, symbol)

        async def _parse_with_ins_id(data: Any) -> list[dict[str, Any]]:
            if isinstance(data, dict):
                returned_symbol = data.get("l18") or data.get("symbol")
                if returned_symbol and _normalize_persian(str(returned_symbol).strip()) != _normalize_persian(symbol):
                    from brsapi.parsers.errors import BrsApiParseError

                    raise BrsApiParseError("NAV returned a different fund symbol", code="unexpected_shape")
            rec = TsetmcParser.parse_nav(data)
            if rec:
                rec["symbol"] = symbol
                if ins_id:
                    rec["ins_id"] = ins_id
                # Normalize the API date (Persian digits / slashes) so the
                # dedup comparisons always use YYYY-MM-DD.
                if rec.get("date"):
                    rec["date"] = _normalize_codal_date(str(rec["date"]))
                # Drop records whose (symbol, date) we already stored so the
                # table never accumulates same-day duplicates.
                d = rec.get("date")
                if d:
                    existing = (
                        await session.execute(
                            select(NavRecordModel.id)
                            .where(
                                NavRecordModel.symbol == symbol,
                                NavRecordModel.date == d,
                                valid_nav_observation_sql(NavRecordModel.nav_issue, NavRecordModel.nav_redemption),
                            )
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if existing is not None and not force_refresh:
                        return None
            return rec

        return await self.sync(
            endpoint=BrsApiEndpoints.NAV,
            parser=_parse_with_ins_id,
            model_class=NavRecordModel,
            params={"l18": symbol},
            session=session,
        )

    async def sync_nav_all(
        self,
        session: AsyncSession,
        symbols: list[str] | None = None,
        sleep_seconds: float = 11.0,
        max_symbols: int | None = None,
        force_refresh: bool = False,
    ) -> SyncReport:
        """
        Sync NAV for a list of ETF/fund symbols sequentially.

        Symbols that already hold today's NAV are skipped with a single cheap
        DB query (no API call, no sleep), so the second daily run is nearly
        free and interrupted runs resume naturally.

        Symbols are deduped and TSETMC name-collision twins (``ابتکار2``,
        ``آتیه ملت4``) are folded onto their base symbol (see
        :func:`canonical_nav_symbol`) so the ~40% of fund-sector snapshot
        symbols that are aliases never reach the API as a guaranteed HTTP 502.

        Args:
            session: Database session.
            symbols: List of symbols to sync. If None, queries the DB for
                symbols whose sector contains "صندوق" or "fund".
            sleep_seconds: Delay between requests to respect the NAV endpoint
                rate limit (1 req / 10s → default 11s).
            max_symbols: Cap the number of symbols processed in this run.
                ``None`` or a non-positive value means "no limit".
        """
        from sqlalchemy import select

        if symbols is None:
            symbols = await self._get_fund_symbols(session)

        # Drop empty/whitespace-only symbols silently
        symbols = [s for s in symbols if s and str(s).strip()]

        if not symbols:
            return SyncReport(
                endpoint=BrsApiEndpoints.NAV.path,
                success=True,
                items_count=0,
                error="No fund symbols found",
            )

        symbols = _dedupe_symbols(symbols)

        # Fold TSETMC duplicate-name twins (``ابتکار2``) onto their base symbol
        # (``ابتکار``) before spending quota: the NAV source only knows the base
        # name, so every suffixed twin is a guaranteed HTTP 502 (~40s with
        # retries). Kept out of ``failed_symbols`` because nothing failed — the
        # symbol is an alias of one we do fetch.
        known_symbols = set(symbols)
        normalized_symbols: list[str] = []
        canonical: list[str] = []
        for symbol in symbols:
            base = canonical_nav_symbol(symbol, known_symbols)
            if base != symbol:
                normalized_symbols.append(symbol)
            canonical.append(base)
        if normalized_symbols:
            symbols = _dedupe_symbols(canonical)
            logger.info(
                "NAV sync: folded %d duplicate-name symbol(s) onto their base (%d unique left)",
                len(normalized_symbols),
                len(symbols),
            )

        from brsapi.nav_policy import fund_nav_symbols, valid_nav_observation_sql

        eligible = await fund_nav_symbols(session, symbols)
        not_applicable = [symbol for symbol in symbols if symbol not in eligible]
        symbols = [symbol for symbol in symbols if symbol in eligible]
        if not symbols and not_applicable:
            return SyncReport(
                endpoint=BrsApiEndpoints.NAV.path, success=True, skipped=True,
                outcome="not_applicable", not_applicable_symbols=not_applicable,
            )

        # Optional per-run cap (used by the on-demand management endpoint).
        if max_symbols is not None and max_symbols > 0:
            symbols = symbols[:max_symbols]

        # Fast path: drop symbols that already hold today's NAV in one query.
        # sync_nav would skip them anyway, but doing it here avoids the 11s
        # sleep per skipped symbol — a second daily run then finishes in ~1s.
        today_jalali = today_jalali_tehran()
        if force_refresh:
            done = set()
        else:
            try:
                done_rows = await session.execute(
                    select(NavRecordModel.symbol)
                    .where(
                        NavRecordModel.date == today_jalali,
                        valid_nav_observation_sql(NavRecordModel.nav_issue, NavRecordModel.nav_redemption),
                    )
                    .distinct()
                )
                done = {row[0] for row in done_rows if row[0]}
            except Exception:
                logger.warning("Could not pre-filter today's NAV symbols", exc_info=True)
                done = set()
        skipped_symbols: list[str] = [s for s in symbols if s in done]
        todo = [s for s in symbols if s not in done]

        start_time = time.monotonic()
        success_count = 0
        fail_count = 0
        total_items = 0
        failed_symbols: list[str] = []
        no_data_symbols: list[str] = []
        stored_symbols = 0

        if not todo:
            logger.info("NAV sync: all %d symbols already have today's NAV — skipped", len(symbols))
            return SyncReport(
                endpoint=BrsApiEndpoints.NAV.path,
                success=True,
                items_count=0,
                skipped=True,
                skipped_symbols=skipped_symbols,
                normalized_symbols=normalized_symbols,
                not_applicable_symbols=not_applicable,
                duration_ms=(time.monotonic() - start_time) * 1000,
            )

        logger.info(
            "NAV sync: %d symbols to fetch (%d already done today)",
            len(todo),
            len(symbols) - len(todo),
        )

        for i, symbol in enumerate(todo):
            if i > 0 and sleep_seconds > 0:
                await asyncio.sleep(sleep_seconds)

            try:
                # Guard against a hung API call stalling the whole run. The
                # client itself retries up to 4× with a 30s request timeout +
                # backoff (~127s worst case), so the outer guard must be larger.
                if force_refresh:
                    report = await asyncio.wait_for(
                        self.sync_nav(session, symbol, force_refresh=True), timeout=150
                    )
                else:
                    report = await asyncio.wait_for(
                        self.sync_nav(session, symbol), timeout=150
                    )
                if report.success:
                    success_count += 1
                    total_items += report.items_count
                    if report.skipped:
                        # sync_nav re-checks and can still skip (e.g. the
                        # fast-path query above failed, or today's NAV was
                        # written by a concurrent run).
                        skipped_symbols.append(symbol)
                    elif report.items_count == 0:
                        # Fetch succeeded but the source returned nothing new
                        # (it may still be serving yesterday's NAV). ``success``
                        # stays True but the symbol is flagged so an empty run
                        # is not mistaken for real data.
                        no_data_symbols.append(symbol)
                    else:
                        stored_symbols += 1
                else:
                    fail_count += 1
                    failed_symbols.append(symbol)
                    logger.warning("NAV sync failed for %s: %s", symbol, report.error)
            except TimeoutError:
                fail_count += 1
                failed_symbols.append(symbol)
                logger.warning("NAV sync timed out for %s", symbol)
            except Exception:
                fail_count += 1
                failed_symbols.append(symbol)
                logger.exception("NAV sync exception for %s", symbol)

            if (i + 1) % 10 == 0:
                logger.info(
                    "NAV sync progress: %d/%d symbols (%d ok, %d fail)",
                    i + 1,
                    len(todo),
                    success_count,
                    fail_count,
                )

        duration_ms = (time.monotonic() - start_time) * 1000
        success = fail_count == 0
        error: str | None = None
        if not success:
            shown = failed_symbols[:10]
            suffix = f" and {len(failed_symbols) - 10} more" if len(failed_symbols) > 10 else ""
            error = f"{fail_count} symbols failed: {', '.join(shown)}{suffix}"

        logger.info(
            "NAV sync done: %d new rows (%d symbols stored, %d no-data, %d skipped, %d failed)",
            total_items,
            stored_symbols,
            len(no_data_symbols),
            len(skipped_symbols),
            len(failed_symbols),
        )

        return SyncReport(
            endpoint=BrsApiEndpoints.NAV.path,
            success=success,
            items_count=total_items,
            duration_ms=duration_ms,
            error=error,
            failed_symbols=failed_symbols,
            skipped_symbols=skipped_symbols,
            no_data_symbols=no_data_symbols,
            normalized_symbols=normalized_symbols,
            not_applicable_symbols=not_applicable,
        )

    async def _get_fund_symbols(self, session: AsyncSession) -> list[str]:
        """Use small canonical catalogs, then re-check NAV eligibility.

        ``brsapi_symbol_snapshots`` is a large Timescale-backed table.  It is
        not a suitable discovery source for a daily NAV run because a sector
        scan can hold the run for minutes.  The canonical ``funds`` catalog
        and ``instrument_master`` contain the same identity evidence at a
        bounded size, so use them for discovery and leave snapshots to the
        data-refresh pipeline.
        """
        from brsapi.nav_policy import fund_nav_symbols
        from models.fund import FundModel
        from models.instrument_master import InstrumentMasterModel

        try:
            rows = await session.execute(select(FundModel.symbol))
            funds = [symbol for (symbol,) in rows if symbol]
            instrument_rows = await session.execute(
                select(InstrumentMasterModel.l18)
                .where(
                    or_(
                        fund_sector_sql_condition(InstrumentMasterModel.cs),
                        fund_sector_sql_condition(InstrumentMasterModel.cs_sub),
                    )
                )
                .distinct()
            )
            instrument_symbols = [symbol for (symbol,) in instrument_rows if symbol]
            candidates = _dedupe_symbols(funds + instrument_symbols)
            eligible = await fund_nav_symbols(session, candidates)
            return [symbol for symbol in candidates if symbol in eligible]
        except SQLAlchemyError:
            logger.warning("Fund NAV catalog lookup failed; no requests will be made")
            return []

    async def get_alerted_fund_symbols(self, session: AsyncSession) -> list[str]:
        """Return only fund symbols that have an active user alert.

        The new alert-engine monitors carry an evidenced category, so those
        rows are safe to use directly.  Legacy ``alerts`` rows only carry a
        symbol; they are admitted only after the symbol is found in a BrsApi
        snapshot/detail row classified as a fund.  A free-text alert can
        therefore never cause NAV calls for a stock or an unknown symbol.
        """
        from sqlalchemy import select

        from models.alert import AlertModel
        from models.alert_engine import AlertMonitorModel

        fund_categories = (
            "equity_fund",
            "leveraged_fund",
            "fixed_income_fund",
            "commodity_fund",
            "fund_other",
        )
        monitor_rows = await session.execute(
            select(AlertMonitorModel.symbol).where(
                AlertMonitorModel.status == "active",
                AlertMonitorModel.category.in_(fund_categories),
                AlertMonitorModel.symbol.is_not(None),
            )
        )
        confirmed = [str(row[0]).strip() for row in monitor_rows if row[0]]

        legacy_rows = await session.execute(
            select(AlertModel.symbol).where(
                AlertModel.enabled.is_(True),
                AlertModel.symbol.is_not(None),
                AlertModel.symbol != "",
            )
        )
        legacy_candidates = _dedupe_symbols(
            [str(row[0]).strip() for row in legacy_rows if row[0]]
        )
        if legacy_candidates:
            # ``AllSymbols.php?type=1`` mixes equities and funds, and a
            # fixed-income fund may be labelled ``سهامی`` in a provider
            # sector field.  The canonical ``funds`` row is stronger
            # instrument evidence than that display label, so include it in
            # the server-side fund set used by the 2-minute alert refresh.
            try:
                from models.fund import FundModel

                fund_rows = await session.execute(
                    select(FundModel.symbol).where(
                        FundModel.symbol.in_(legacy_candidates),
                    )
                )
                confirmed.extend(str(row[0]).strip() for row in fund_rows if row[0])
            except Exception:  # noqa: BLE001 — legacy schema may not have funds
                logger.warning("Canonical fund identity lookup unavailable", exc_info=True)

            snapshot_rows = await session.execute(
                select(SymbolSnapshotModel.symbol)
                .where(
                    SymbolSnapshotModel.symbol.in_(legacy_candidates),
                    fund_sector_sql_condition(SymbolSnapshotModel.sector),
                )
                .distinct()
            )
            detail_rows = await session.execute(
                select(SymbolDetailModel.symbol)
                .where(
                    SymbolDetailModel.symbol.in_(legacy_candidates),
                    (SymbolDetailModel.isin.like("IRT%"))
                    | fund_sector_sql_condition(SymbolDetailModel.sector)
                    | fund_sector_sql_condition(SymbolDetailModel.sub_sector),
                )
                .distinct()
            )
            confirmed.extend(str(row[0]).strip() for row in snapshot_rows if row[0])
            confirmed.extend(str(row[0]).strip() for row in detail_rows if row[0])
        return _dedupe_symbols([symbol for symbol in confirmed if symbol])

    async def get_alerted_symbols(self, session: AsyncSession) -> list[str]:
        """Return distinct symbols belonging to enabled or active alerts."""
        from sqlalchemy import select

        from models.alert import AlertModel
        from models.alert_engine import AlertMonitorModel

        monitor_rows = await session.execute(
            select(AlertMonitorModel.symbol).where(
                AlertMonitorModel.status == "active",
                AlertMonitorModel.symbol.is_not(None),
                AlertMonitorModel.symbol != "",
            )
        )
        legacy_rows = await session.execute(
            select(AlertModel.symbol).where(
                AlertModel.enabled.is_(True),
                AlertModel.symbol.is_not(None),
                AlertModel.symbol != "",
            )
        )
        symbols = [
            str(row[0]).strip()
            for row in (*monitor_rows.all(), *legacy_rows.all())
            if row[0]
        ]
        return _dedupe_symbols(symbols)

    # ── Transactions ─────────────────────────────────
    async def sync_transactions(
        self, session: AsyncSession, symbol: str, date: str | None = None
    ) -> SyncReport:
        """Sync intraday trades (ریز معاملات) for a symbol.

        BrsApi expects the ``date`` parameter in **Jalali (Shamsi)** format
        (e.g. ``1404-02-22``). Gregorian input (``2026-08-04``) is converted
        automatically via :func:`_to_jalali_date`.
        """
        ins_id = await self._lookup_ins_id(session, symbol)
        # The provider treats an omitted date as "latest", but storing that
        # response with an empty trade_date makes the replay key nullable and
        # allows duplicate rows on every two-minute alert refresh.  Resolve
        # the current Tehran trading date explicitly; callers may still pass
        # a Gregorian or Jalali date for historical/manual runs.
        jalali_date_str = _to_jalali_date(date) if date else today_jalali_tehran()
        params = {"l18": symbol, "date": jalali_date_str}
        gregorian_date_val: datetime_date | None = None
        if jalali_date_str and len(jalali_date_str) == 10:
            try:
                import jdatetime as _jdt
                y, m, d = map(int, jalali_date_str.split("-"))
                gregorian_date_val = _jdt.date(y, m, d).togregorian()
            except Exception:
                pass

        def _parse_with_ins_id(data: Any) -> list[dict[str, Any]]:
            records = TsetmcParser.parse_transactions(data)
            for ordinal, r in enumerate(records, start=1):
                # ``id`` from the API is a per-symbol counter (starts at 1 for
                # every symbol) — using it as the PK would collide across
                # symbols and get dropped by ON CONFLICT DO NOTHING. Let the
                # DB autoincrement the PK instead.
                r.pop("id", None)
                r["symbol"] = symbol
                # The requested date (Jalali) is what the trades belong to.
                r["trade_date"] = jalali_date_str
                r["source_key"] = build_intraday_source_key(
                    symbol=symbol,
                    trade_date=jalali_date_str,
                    row=r.get("row"),
                    fallback_ordinal=ordinal,
                )
                # gregorian_date is the TimescaleDB partition key — must be set
                # explicitly; the trigger cannot fill it before TS partitioning.
                r["gregorian_date"] = gregorian_date_val
                if ins_id:
                    r["ins_id"] = ins_id
            return records

        return await self.sync(
            endpoint=BrsApiEndpoints.TRANSACTION,
            parser=_parse_with_ins_id,
            model_class=IntradayTradeModel,
            params=params,
            session=session,
        )

    # ── History (Price) ─────────────────────────────
    async def _lookup_ins_id(
        self, session: AsyncSession, symbol: str
    ) -> str | None:
        """Look up TSETMC internal ``ins_id`` for a given symbol."""
        from sqlalchemy import select

        stmt = (
            select(SymbolSnapshotModel.ins_id)
            .where(SymbolSnapshotModel.symbol == symbol)
            .limit(1)
        )
        result = await session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            # Fall back to SymbolDetailModel
            from brsapi.models import SymbolDetailModel
            stmt2 = (
                select(SymbolDetailModel.ins_id)
                .where(SymbolDetailModel.symbol == symbol)
                .limit(1)
            )
            result2 = await session.execute(stmt2)
            row = result2.scalar_one_or_none()
        return str(row) if row else None

    async def sync_history_price(
        self, session: AsyncSession, symbol: str
    ) -> SyncReport:
        """Sync daily historical prices for a symbol."""

        ins_id = await self._lookup_ins_id(session, symbol)

        def _parse_with_symbol(data: Any) -> list[dict[str, Any]]:
            records = TsetmcParser.parse_history_price(data)
            for r in records:
                r["symbol"] = symbol
                if ins_id:
                    r["ins_id"] = ins_id
            return records

        return await self.sync(
            endpoint=BrsApiEndpoints.HISTORY_PRICE,
            parser=_parse_with_symbol,
            model_class=HistoricalDailyModel,
            params={"l18": symbol, "type": "0"},
            session=session,
            # History.php returns the complete per-symbol series.  Replace the
            # scoped snapshot only after a valid payload has been parsed so a
            # failed provider response cannot erase the previous history.
            truncate_first=True,
            replace_filter={"symbol": symbol},
        )

    # ── History (Real/Legal) ───────────────────────
    async def sync_history_real_legal(
        self, session: AsyncSession, symbol: str
    ) -> SyncReport:
        """Sync daily real/legal breakdown for a symbol."""

        ins_id = await self._lookup_ins_id(session, symbol)

        def _parse_with_symbol_rl(data: Any) -> list[dict[str, Any]]:
            records = TsetmcParser.parse_history_real_legal(data)
            for r in records:
                r["symbol"] = symbol
                if ins_id:
                    r["ins_id"] = ins_id
            return records

        return await self.sync(
            endpoint=BrsApiEndpoints.HISTORY_REALLEGAL,
            parser=_parse_with_symbol_rl,
            model_class=HistoricalRealLegalModel,
            params={"l18": symbol, "type": "1"},
            session=session,
            # This endpoint also returns the complete per-symbol series; keep
            # replacement scoped to the requested symbol and transactional.
            truncate_first=True,
            replace_filter={"symbol": symbol},
        )

    # ── Symbol Detail ───────────────────────────────
    async def sync_symbol_detail(
        self, session: AsyncSession, symbol: str
    ) -> SyncReport:
        """Sync enriched detail for a single symbol."""
        ins_id = await self._lookup_ins_id(session, symbol)

        def _parse_with_ins_id(data: Any) -> dict[str, Any] | None:
            rec = TsetmcParser.parse_symbol_detail(data)
            if rec and ins_id:
                rec["ins_id"] = ins_id
            return rec

        report = await self.sync(
            endpoint=BrsApiEndpoints.SYMBOL_DETAIL,
            parser=_parse_with_ins_id,
            model_class=SymbolDetailModel,
            params={"l18": symbol},
            session=session,
        )
        if report.success and report.items_count:
            # Keep the canonical instrument registry in the same write path as
            # provider-backed Symbol.php details. The repository is filtered
            # to this symbol so an alerted-symbol refresh does not rescan or
            # rewrite the whole detail table.
            try:
                from repositories.instrument_master_repository import (
                    sync_instrument_master_from_symbol_details,
                )

                master_report = await sync_instrument_master_from_symbol_details(
                    session,
                    symbols=[symbol],
                )
                if master_report.get("prepared_rows", 0) == 0:
                    logger.warning(
                        "Symbol.php detail stored without a canonical instrument row: %s",
                        symbol,
                    )
            except Exception:  # noqa: BLE001 — detail sync remains observable
                logger.exception("Canonical instrument sync failed for %s", symbol)
        return report

    # ── Shareholder ─────────────────────────────────
    async def sync_shareholders(
        self, session: AsyncSession, symbol: str
    ) -> SyncReport:
        """Sync shareholder composition for a symbol.

        ``Shareholder.php`` returns the LATEST composition and carries no
        ``date`` field, so every record is stamped with the fetch date
        (Gregorian ``YYYY-MM-DD``) — keeping the ``date`` column non-NULL
        for the latest-status sync used by the daily 13:30 job and the
        manual full-market backfill.
        """
        ins_id = await self._lookup_ins_id(session, symbol)
        # Local server date matches the DB's ``func.now()`` for ``created_at``
        # (the dual-date trigger derives gregorian/shamsi from it the same way).
        fetch_date = now_tehran().strftime("%Y-%m-%d")

        def _parse_with_ins_id(data: Any) -> list[dict[str, Any]]:
            records = TsetmcParser.parse_shareholders(data)
            for r in records:
                r["symbol"] = symbol
                if ins_id:
                    r["ins_id"] = ins_id
                # API has no date field — use the fetch date so the column
                # is never NULL (matches the backfill semantics).
                r["date"] = fetch_date
            return records

        return await self.sync(
            endpoint=BrsApiEndpoints.SHAREHOLDER,
            parser=_parse_with_ins_id,
            model_class=ShareholderRecordModel,
            params={"l18": symbol},
            # Shareholder.php returns the latest composition without a source
            # timestamp. Keep exactly one replaceable snapshot per symbol/day,
            # but perform the delete only after a valid response has parsed.
            truncate_first=True,
            replace_filter={"symbol": symbol, "date": fetch_date},
            session=session,
        )

    # ── Candlestick ─────────────────────────────────
    async def sync_candlesticks(
        self,
        session: AsyncSession,
        symbol: str,
        candle_type: str = "3",
        count: int | None = None,
    ) -> SyncReport:
        """Sync candlestick data for a symbol.

        Args:
            session: Database session.
            symbol: Symbol name (e.g. ``فولاد``).
            candle_type: API type — ``1`` realtime (2-min bars),
                ``2`` unadjusted daily, ``3`` adjusted daily (default).
            count: Optional number of candles to request (e.g. ``120`` for
                realtime intraday bars). ``None`` = API default (full series).
        """
        ins_id = await self._lookup_ins_id(session, symbol)

        def _parse_with_ins_id(data: Any) -> list[dict[str, Any]]:
            records = TsetmcParser.parse_candlesticks(data)
            for r in records:
                r["symbol"] = symbol
                # Tag every record with the requested type so the
                # ``candle_type`` column is never NULL/mismatched — previously
                # the column was left to its default and ``get_candlesticks``
                # (which filters by type) could not find any rows.
                r["candle_type"] = candle_type
                if ins_id:
                    r["ins_id"] = ins_id
            return records

        params: dict[str, str] = {"l18": symbol, "type": candle_type}
        if count is not None and count > 0:
            params["count"] = str(count)
        elif candle_type == "2":
            # The unadjusted daily endpoint (type=2) returns ``no_data``
            # when ``count`` is omitted — unlike type=3 which defaults to the
            # full 4200-bar series. Request the full series explicitly.
            params["count"] = "4200"

        return await self.sync(
            endpoint=BrsApiEndpoints.CANDLESTICK,
            parser=_parse_with_ins_id,
            model_class=CandlestickModel,
            params=params,
            # Realtime bars are a replaceable intraday snapshot.  Ask the
            # generic pipeline to replace only this symbol/type *after* the
            # response has been fetched and parsed successfully; deleting
            # before fetch would lose the last valid series on timeout or a
            # malformed provider payload.
            truncate_first=candle_type == "1",
            replace_filter=(
                {"symbol": symbol, "candle_type": candle_type}
                if candle_type == "1"
                else None
            ),
            session=session,
        )

    # ── IME Futures ─────────────────────────────────
    async def sync_ime_futures(self, session: AsyncSession) -> SyncReport:
        """Sync IME futures contracts."""
        return await self.sync(
            endpoint=BrsApiEndpoints.IME_FUTURES,
            parser=ImeParser.parse_futures,
            model_class=ImeFutureModel,
            params=None,
            dedup_seconds=60,
            session=session,
        )

    # ── IME Options ─────────────────────────────────
    async def sync_ime_options(self, session: AsyncSession) -> SyncReport:
        """Sync IME option contracts."""
        return await self.sync(
            endpoint=BrsApiEndpoints.IME_OPTION,
            parser=ImeParser.parse_options,
            model_class=ImeOptionModel,
            params=None,
            dedup_seconds=60,
            session=session,
        )

    # ── IME Certificates ────────────────────────────
    async def sync_ime_certificates(self, session: AsyncSession) -> SyncReport:
        """Sync IME certificate/depository receipts."""
        return await self.sync(
            endpoint=BrsApiEndpoints.IME_CERTIFICATE,
            parser=ImeParser.parse_certificates,
            model_class=ImeCertificateModel,
            params=None,
            dedup_seconds=60,
            session=session,
        )

    # ── IME Funds ───────────────────────────────────
    async def sync_ime_funds(self, session: AsyncSession) -> SyncReport:
        """Sync IME commodity funds."""
        return await self.sync(
            endpoint=BrsApiEndpoints.IME_FUND,
            parser=ImeParser.parse_funds,
            model_class=ImeFundModel,
            params=None,
            dedup_seconds=60,
            session=session,
        )

    # ── IME Physical Trades ─────────────────────────
    async def sync_ime_physical(
        self,
        session: AsyncSession,
        date_start: str | None = None,
        date_end: str | None = None,
    ) -> SyncReport:
        """Sync IME physical trade records."""
        params: dict[str, str] = {}
        if date_start:
            params["date_start"] = date_start
        if date_end:
            params["date_end"] = date_end
        return await self.sync(
            endpoint=BrsApiEndpoints.IME_PHYSICAL,
            parser=ImeParser.parse_physical_trades,
            model_class=ImePhysicalTradeModel,
            params=params or None,
            session=session,
        )

    # ── Options (TSETMC) ────────────────────────────
    async def sync_options(self, session: AsyncSession) -> SyncReport:
        """Sync TSETMC option contracts."""
        return await self.sync(
            endpoint=BrsApiEndpoints.OPTION,
            parser=TsetmcParser.parse_options,
            model_class=OptionSnapshotModel,
            params=None,
            dedup_seconds=60,
            session=session,
        )

    # ── Gold & Coins ────────────────────────────────
    async def sync_gold_coin(self, session: AsyncSession) -> SyncReport:
        """Sync gold & coin prices (legacy endpoint).

        DEPRECATED: /Market/Coin.php returns HTTP 404 since ~June 2026.
        Use sync_gold_currency() which fetches from /Market/Gold_Currency.php
        and stores gold data in GoldCoinPriceModel.
        """
        logger.warning("sync_gold_coin(): /Market/Coin.php is deprecated (HTTP 404). Use sync_gold_currency() instead.")
        return await self.sync(
            endpoint=BrsApiEndpoints.GOLD_COIN,
            parser=GoldCoinParser.parse,
            model_class=GoldCoinPriceModel,
            params=None,
            dedup_seconds=30,
            session=session,
        )

    # ── Gold & Currency (Combined, Free-Tier) ────────
    async def sync_gold_currency(self, session: AsyncSession) -> list[SyncReport]:
        """
        Sync gold, currency & crypto in a single API call using the free-tier
        ``/Market/Gold_Currency.php`` endpoint.

        Returns one ``SyncReport`` per section (gold, currency, cryptocurrency).
        """
        reports: list[SyncReport] = []
        start_all = time.monotonic()

        sync_log, raw_payload = self._ensure_repos(session)
        client = await self._ensure_client()

        # 1. Fetch the raw API response once
        result = await client.fetch(BrsApiEndpoints.GOLD_CURRENCY, params=None)

        if not result.success:
            err_outcome = _fetch_outcome(result)
            err_report = SyncReport(
                endpoint="Gold_Currency.php",
                success=False,
                outcome=err_outcome,
                error=result.error,
            )
            reports.append(err_report)
            # Log the failure
            await sync_log.record(
                endpoint="Gold_Currency.php",
                category="commodity",
                status="error",
                error_message=result.error,
                duration_ms=int((time.monotonic() - start_all) * 1000),
                outcome=err_outcome,
            )
            return reports

        data = result.value.data

        # 2. Parse each section and store into the correct table
        sections: list[tuple[str, Callable[[Any], Any], type, str, str]] = [
            ("gold", GoldCurrencyParser.parse_gold, GoldCoinPriceModel, "Gold/Coin", "gold_coin_prices"),
            ("currency", GoldCurrencyParser.parse_currency, CurrencyPriceModel, "Currency", "currency_prices"),
            ("cryptocurrency", GoldCurrencyParser.parse_crypto, CryptoPriceModel, "Crypto", "crypto_prices"),
        ]

        for section_name, parser_fn, model_class, label, _table_name in sections:
            start = time.monotonic()
            try:
                records = parser_fn(data)
            except Exception as exc:
                logger.exception("Parse error for Gold_Currency/%s", section_name)
                elapsed_ms = (time.monotonic() - start) * 1000
                parse_message = _parse_error_message(exc)
                report = SyncReport(
                    endpoint=f"Gold_Currency/{section_name}",
                    success=False,
                    outcome="parse_error",
                    error=parse_message,
                    duration_ms=elapsed_ms,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"Gold_Currency/{section_name}",
                    category="commodity",
                    status="error",
                    error_message=parse_message,
                    duration_ms=elapsed_ms,
                    outcome="parse_error",
                )
                continue

            if not records:
                elapsed_ms = (time.monotonic() - start) * 1000
                report = SyncReport(
                    endpoint=f"Gold_Currency/{section_name}",
                    success=True,
                    outcome="empty",
                    items_count=0,
                    duration_ms=elapsed_ms,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"Gold_Currency/{section_name}",
                    category="commodity",
                    status="success",
                    items_count=0,
                    duration_ms=elapsed_ms,
                    outcome="empty",
                )
                continue

            repo = BulkUpsertRepository(session, model_class)
            # Use upsert instead of truncate + insert to avoid data loss
            # if the insert fails, previous data is preserved.
            on_conflict_update = model_class is SymbolSnapshotModel
            conflict_target = ["symbol", "fetched_at"] if on_conflict_update else None
            try:
                total = await repo.bulk_insert(
                    records,
                    on_conflict_update=on_conflict_update,
                    conflict_target=conflict_target,
                )
                await session.flush()
                elapsed_ms = (time.monotonic() - start) * 1000
                logger.info("Gold_Currency/%s → %d records in %.0fms", label, total, elapsed_ms)
                report = SyncReport(
                    endpoint=f"Gold_Currency/{section_name}",
                    success=True,
                    outcome="success",
                    items_count=total,
                    duration_ms=elapsed_ms,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"Gold_Currency/{section_name}",
                    category="commodity",
                    status="success",
                    items_count=total,
                    duration_ms=elapsed_ms,
                    outcome="success",
                )
                # Commit per section: a later section's failure must not roll
                # back sections already reported as successful.
                await session.commit()
            except Exception as exc:
                await session.rollback()
                elapsed_ms = (time.monotonic() - start) * 1000
                logger.exception("DB error for Gold_Currency/%s", section_name)
                report = SyncReport(
                    endpoint=f"Gold_Currency/{section_name}",
                    success=False,
                    outcome="storage_error",
                    error=f"DBError: {exc}",
                    duration_ms=elapsed_ms,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"Gold_Currency/{section_name}",
                    category="commodity",
                    status="error",
                    error_message=f"DBError: {exc}",
                    duration_ms=elapsed_ms,
                    outcome="storage_error",
                )
                # After a rollback, stop processing further sections
                break

        # Store raw payload once
        if result.value.raw_bytes is not None:
            try:
                await raw_payload.store(
                    endpoint="Gold_Currency.php",
                    payload=result.value.raw_bytes.decode("utf-8", errors="replace"),
                    status_code=result.value.status_code,
                )
                await session.flush()
            except Exception:
                logger.warning("Failed to store raw payload for Gold_Currency.php", exc_info=True)

        await session.commit()
        return reports

    async def sync_iran_rates(
        self,
        session: AsyncSession,
        sections: str = "gold,currency",
        provider: IranRatesProvider | None = None,
    ) -> list[SyncReport]:
        """Store Tehran free-market gold and currency rates from NerkhAra.

        This path intentionally does not convert units or overwrite stale
        values with synthetic zeros. Existing rows are replaced only within
        the requested section, matching the prior Gold/Currency refresh scope.
        """
        sync_log, _raw_payload = self._ensure_repos(session)
        provider = provider or IranRatesProvider()
        requested = [section.strip() for section in sections.split(",") if section.strip()]

        try:
            rows = await provider.fetch_rows()
        except Exception as exc:  # noqa: BLE001 — provider boundary
            message = f"NerkhAra: {type(exc).__name__}: {exc}"
            reports = []
            for section in requested:
                report = SyncReport(
                    endpoint=f"NerkhAra/{section}",
                    success=False,
                    outcome="source_error",
                    error=message,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"NerkhAra/{section}",
                    category="commodity",
                    status="error",
                    error_message=message,
                    outcome="source_error",
                )
            await session.commit()
            return reports

        reports: list[SyncReport] = []
        for section in requested:
            section_rows = [row for row in rows if row.get("section") == section]
            if not section_rows:
                report = SyncReport(
                    endpoint=f"NerkhAra/{section}",
                    success=True,
                    outcome="empty",
                    items_count=0,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"NerkhAra/{section}",
                    category="commodity",
                    status="success",
                    items_count=0,
                    outcome="empty",
                )
                continue

            start = time.monotonic()
            try:
                repo = BulkUpsertRepository(session, GoldCurrencyProPriceModel)
                await repo.delete_where("section", section)
                total = await repo.bulk_insert(section_rows)
                await session.flush()
                report = SyncReport(
                    endpoint=f"NerkhAra/{section}",
                    success=True,
                    outcome="success",
                    items_count=total,
                    duration_ms=(time.monotonic() - start) * 1000,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"NerkhAra/{section}",
                    category="commodity",
                    status="success",
                    items_count=total,
                    duration_ms=report.duration_ms,
                    outcome="success",
                )
                await session.commit()
            except Exception as exc:  # noqa: BLE001 — storage boundary
                await session.rollback()
                message = f"DBError: {exc}"
                report = SyncReport(
                    endpoint=f"NerkhAra/{section}",
                    success=False,
                    outcome="storage_error",
                    error=message,
                    duration_ms=(time.monotonic() - start) * 1000,
                )
                reports.append(report)
                await sync_log.record(
                    endpoint=f"NerkhAra/{section}",
                    category="commodity",
                    status="error",
                    error_message=message,
                    duration_ms=report.duration_ms,
                    outcome="storage_error",
                )
        return reports

    # ── Gold & Currency Pro (real-time sections) ────────
    async def sync_gold_currency_pro(
        self, session: AsyncSession, sections: str = "gold,currency,cryptocurrency"
    ) -> list[SyncReport]:
        """
        Sync gold, currency & crypto from the **Pro** endpoint
        ``/Market/Gold_Currency_Pro.php?section=...``.

        Args:
            sections: Comma-separated section names (default: all three).

        Returns one ``SyncReport`` per section.
        """
        requested_sections = [s.strip() for s in sections.split(",") if s.strip()]
        local_sections = [s for s in requested_sections if s in {"gold", "currency"}]
        reports: list[SyncReport] = []
        if local_sections:
            reports.extend(await self.sync_iran_rates(session, ",".join(local_sections)))
            requested_sections = [s for s in requested_sections if s not in {"gold", "currency"}]
            if not requested_sections:
                return reports
            sections = ",".join(requested_sections)

        start_all = time.monotonic()

        sync_log, raw_payload = self._ensure_repos(session)
        client = await self._ensure_client()

        # Fetch once with all requested sections
        result = await client.fetch(
            BrsApiEndpoints.GOLD_CURRENCY_PRO,
            params={"section": sections},
        )

        if not result.success:
            err_outcome = _fetch_outcome(result)
            err_report = SyncReport(
                endpoint="Gold_Currency_Pro.php (section)",
                success=False,
                outcome=err_outcome,
                error=result.error,
            )
            reports.append(err_report)
            await sync_log.record(
                endpoint="Gold_Currency_Pro.php (section)",
                category="commodity",
                status="error",
                error_message=result.error,
                duration_ms=int((time.monotonic() - start_all) * 1000),
                outcome=err_outcome,
            )
            return reports

        data = result.value.data

        section_names = [s.strip() for s in sections.split(",")]
        parser_map = {
            "gold": (GoldCurrencyProParser.parse_gold, GoldCurrencyProPriceModel, "Gold (Pro)"),
            "currency": (GoldCurrencyProParser.parse_currency, GoldCurrencyProPriceModel, "Currency (Pro)"),
            "cryptocurrency": (GoldCurrencyProParser.parse_crypto, GoldCurrencyProPriceModel, "Crypto (Pro)"),
        }

        for section_name in section_names:
            if section_name not in parser_map:
                logger.warning("Unknown section: %s", section_name)
                continue

            parser_fn, model_class, label = parser_map[section_name]
            start = time.monotonic()

            try:
                records = parser_fn(data)
            except Exception as exc:
                logger.exception("Parse error for Gold_Currency_Pro/%s", section_name)
                elapsed_ms = (time.monotonic() - start) * 1000
                parse_message = _parse_error_message(exc)
                report = SyncReport(endpoint=f"Gold_Currency_Pro/{section_name}", success=False, outcome="parse_error", error=parse_message, duration_ms=elapsed_ms)
                reports.append(report)
                await sync_log.record(endpoint=f"Gold_Currency_Pro/{section_name}", category="commodity", status="error", error_message=parse_message, duration_ms=elapsed_ms, outcome="parse_error")
                continue

            if not records:
                elapsed_ms = (time.monotonic() - start) * 1000
                report = SyncReport(endpoint=f"Gold_Currency_Pro/{section_name}", success=True, outcome="empty", items_count=0, duration_ms=elapsed_ms)
                reports.append(report)
                await sync_log.record(endpoint=f"Gold_Currency_Pro/{section_name}", category="commodity", status="success", items_count=0, duration_ms=elapsed_ms, outcome="empty")
                continue

            repo = BulkUpsertRepository(session, model_class)
            try:
                # Replace only this section's rows. TRUNCATE here would delete
                # the sections written earlier in this same loop.
                await repo.delete_where("section", section_name)
                total = await repo.bulk_insert(records)
                await session.flush()
                elapsed_ms = (time.monotonic() - start) * 1000
                logger.info("Gold_Currency_Pro/%s → %d records in %.0fms", label, total, elapsed_ms)
                report = SyncReport(endpoint=f"Gold_Currency_Pro/{section_name}", success=True, outcome="success", items_count=total, duration_ms=elapsed_ms)
                reports.append(report)
                await sync_log.record(endpoint=f"Gold_Currency_Pro/{section_name}", category="commodity", status="success", items_count=total, duration_ms=elapsed_ms, outcome="success")
                # Commit per section: a later section's failure must not roll
                # back sections already reported as successful.
                await session.commit()
            except Exception as exc:
                await session.rollback()
                elapsed_ms = (time.monotonic() - start) * 1000
                logger.exception("DB error for Gold_Currency_Pro/%s", section_name)
                report = SyncReport(endpoint=f"Gold_Currency_Pro/{section_name}", success=False, outcome="storage_error", error=f"DBError: {exc}", duration_ms=elapsed_ms)
                reports.append(report)
                await sync_log.record(endpoint=f"Gold_Currency_Pro/{section_name}", category="commodity", status="error", error_message=f"DBError: {exc}", duration_ms=elapsed_ms, outcome="storage_error")
                break

        # Store raw payload once
        if result.value.raw_bytes is not None:
            try:
                await raw_payload.store(endpoint="Gold_Currency_Pro.php", payload=result.value.raw_bytes.decode("utf-8", errors="replace"), status_code=result.value.status_code)
                await session.flush()
            except Exception:
                logger.warning("Failed to store raw payload for Gold_Currency_Pro.php", exc_info=True)

        await session.commit()
        return reports

    # ── Gold & Currency Pro (24h history) ─────────────
    async def sync_gold_currency_pro_history_24h(
        self, session: AsyncSession, symbol: str
    ) -> SyncReport:
        """Sync 24-hour tick history for a symbol from the Pro endpoint."""
        return await self.sync(
            endpoint=BrsApiEndpoints.GOLD_CURRENCY_PRO,
            parser=GoldCurrencyProParser.parse_history_24h,
            model_class=GoldCurrencyProHistory24hModel,
            params={"history": "1", "symbol": symbol},
            truncate_first=True,
            # Refresh only this symbol's 24h history; a bare TRUNCATE would
            # wipe the history of every other symbol (the job loops symbols).
            replace_filter={"symbol": symbol},
            session=session,
        )

    # ── Gold & Currency Pro (daily OHLC history) ─────
    async def sync_gold_currency_pro_daily_history(
        self,
        session: AsyncSession,
        symbol: str,
        date_start: str | None = None,
        date_end: str | None = None,
    ) -> SyncReport:
        """Sync daily OHLC history for a symbol from the Pro endpoint."""
        params: dict[str, str] = {"history": "2", "symbol": symbol}
        if date_start:
            params["date_start"] = date_start
        if date_end:
            params["date_end"] = date_end
        return await self.sync(
            endpoint=BrsApiEndpoints.GOLD_CURRENCY_PRO,
            parser=GoldCurrencyProParser.parse_daily_history,
            model_class=GoldCurrencyProDailyHistoryModel,
            params=params,
            truncate_first=False,
            on_conflict_update=True,
            conflict_target=["symbol", "date"],
            session=session,
        )

    # ── Gold Coin History ────────────────────────────
    async def sync_gold_coin_history(
        self,
        session: AsyncSession,
        date_start: str | None = None,
        date_end: str | None = None,
    ) -> SyncReport:
        """Sync historical gold & coin prices from /Market/CoinHistory.php."""
        params: dict[str, str] = {}
        if date_start:
            params["date_start"] = date_start
        if date_end:
            params["date_end"] = date_end
        return await self.sync(
            endpoint=BrsApiEndpoints.GOLD_COIN_HISTORY,
            parser=GoldCoinParser.parse_history,
            model_class=GoldCoinHistoryModel,
            params=params or None,
            truncate_first=False,
            on_conflict_update=True,
            conflict_target=["symbol", "date"],
            session=session,
        )

    # ── Currency History ─────────────────────────────
    async def sync_currency_history(
        self,
        session: AsyncSession,
        date_start: str | None = None,
        date_end: str | None = None,
    ) -> SyncReport:
        """Sync historical currency prices from /Market/CurrencyHistory.php."""
        params: dict[str, str] = {}
        if date_start:
            params["date_start"] = date_start
        if date_end:
            params["date_end"] = date_end
        return await self.sync(
            endpoint=BrsApiEndpoints.CURRENCY_HISTORY,
            parser=CurrencyParser.parse_history,
            model_class=CurrencyPriceModel,
            params=params or None,
            truncate_first=False,
            session=session,
        )

    # ── Currency ────────────────────────────────────
    async def sync_currency(self, session: AsyncSession) -> SyncReport:
        """Sync currency/forex prices.

        DEPRECATED: /Market/Currency.php returns HTTP 404 since ~June 2026.
        Use sync_gold_currency() which fetches from /Market/Gold_Currency.php
        and stores currency data in CurrencyPriceModel.
        """
        logger.warning("sync_currency(): /Market/Currency.php is deprecated (HTTP 404). Use sync_gold_currency() instead.")
        return await self.sync(
            endpoint=BrsApiEndpoints.CURRENCY,
            parser=CurrencyParser.parse,
            model_class=CurrencyPriceModel,
            params=None,
            dedup_seconds=30,
            session=session,
        )

    # ── Codal ───────────────────────────────────────
    async def _attach_codal_instrument_refs(
        self, session: AsyncSession, records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Attach Codal refs only when the canonical master resolves them.

        Codal announcements often contain only ``l18``.  Older code fell back
        to the legacy ``instruments`` table and copied its id into the
        canonical ``instrument_id`` column, which created orphan references.
        Snapshot provider ids are now used only as exact lookup hints; the
        final link must be a row from ``instrument_master``.  Ambiguous or
        unresolved symbols stay explicitly unlinked.
        """
        if not records:
            return records

        symbols = list({r["symbol"] for r in records if r.get("symbol")})
        if not symbols:
            return records

        from sqlalchemy import or_, select

        from brsapi.models import SymbolSnapshotModel
        from models.instrument_master import InstrumentMasterModel

        provider_ids_by_symbol: dict[str, set[str]] = {}

        stmt = select(
            SymbolSnapshotModel.symbol,
            SymbolSnapshotModel.ins_id,
        ).where(SymbolSnapshotModel.symbol.in_(symbols))
        try:
            result = await session.execute(stmt)
            for row in result:
                if row.symbol and row.ins_id:
                    provider_ids_by_symbol.setdefault(row.symbol, set()).add(str(row.ins_id))
        except Exception as exc:  # noqa: BLE001 — identity enrichment is fail-closed
            logger.warning(
                "Codal snapshot identity lookup failed; continuing without provider hints (%s)",
                type(exc).__name__,
            )

        provider_ids = {
            provider_id
            for values in provider_ids_by_symbol.values()
            for provider_id in values
        }
        conditions = [InstrumentMasterModel.l18.in_(symbols)]
        if provider_ids:
            conditions.extend(
                [
                    InstrumentMasterModel.id.in_(provider_ids),
                    InstrumentMasterModel.brsapi_id.in_(provider_ids),
                ]
            )
        master_rows: list[dict[str, Any]] = []
        try:
            master_result = await session.execute(
                select(
                    InstrumentMasterModel.id,
                    InstrumentMasterModel.l18,
                    InstrumentMasterModel.brsapi_id,
                ).where(or_(*conditions))
            )
            master_rows = [dict(row) for row in master_result.mappings().all()]
        except Exception as exc:  # noqa: BLE001 — unresolved refs must remain NULL
            logger.warning(
                "Codal canonical instrument lookup failed; leaving refs unlinked (%s)",
                type(exc).__name__,
            )
        refs_by_symbol = resolve_unique_instrument_refs(
            symbols=symbols,
            provider_ids_by_symbol=provider_ids_by_symbol,
            master_rows=master_rows,
        )

        for r in records:
            sym = r.get("symbol", "")
            ins_id, instrument_id = refs_by_symbol.get(sym, (None, None))
            r["ins_id"] = ins_id
            r["instrument_id"] = instrument_id

        return records

    async def sync_codal(
        self,
        session: AsyncSession,
        backfill: bool = False,
        start_page: int = 1,
        max_pages: int | None = None,
        on_page_processed: Callable[[int, int], Awaitable[None]] | None = None,
        stop_date: str | None = None,
        date_start: str | None = None,
        date_end: str | None = None,
        date_field: str | None = None,
        l18: str | None = None,
        l30: str | None = None,
        title: str | None = None,
    ) -> SyncReport:
        """Sync Codal announcements with pagination.

        Args:
            session: Database session.
            backfill: If True, fetch all pages until the API end. If False
                (default), stop as soon as a full page yields no new records,
                which makes incremental syncs fast and resumable.
            start_page: First page to fetch (1-indexed).
            max_pages: Optional cap on pages to process (useful for tests).
            on_page_processed: Optional async callback invoked after each page
                with (page_number, cumulative_inserted) — used for resumable
                checkpointing of long archive backfills.
            stop_date: Optional Jalali cutoff ``YYYY-MM-DD`` (e.g. ``1405-04-14``).
                The API returns pages newest-first, so once a page is entirely
                older than this date the sync stops — used to backfill "last
                month" without walking the whole archive.
        """
        start_time = time.monotonic()
        query = validate_codal_query(
            date_start=date_start,
            date_end=date_end,
            date_field=date_field,
            page=start_page,
        )
        normalized_date_start = query.get("date_start")
        normalized_date_end = query.get("date_end")
        normalized_date_field = query.get("date_field")
        if normalized_date_start is not None:
            date_start = str(normalized_date_start)
        if normalized_date_end is not None:
            date_end = str(normalized_date_end)
        if normalized_date_field is not None:
            date_field = str(normalized_date_field)
        if stop_date is not None:
            stop_date = str(
                validate_codal_query(date_start=stop_date)["date_start"]
            )
        client = await self._ensure_client()
        sync_log, _raw_payload = self._ensure_repos(session)
        repo = BulkUpsertRepository(session, CodalAnnouncementModel)

        # Provider date bounds apply to the selected date field, not necessarily publication.
        fixed_params = {
            name: value.strip()
            for name, value in (("l18", l18), ("l30", l30), ("title", title))
            if value and value.strip()
        }
        if stop_date and date_field not in (None, "date_publish"):
            raise ValueError("stop_date requires ordering by publication date")
        if date_start:
            fixed_params["date_start"] = date_start
        if date_end:
            fixed_params["date_end"] = date_end
        if date_field:
            fixed_params["date_field"] = date_field

        current_page = int(query["page"])
        start_page = current_page
        total_inserted = 0
        # When resuming from a non-first page we must fetch once to learn the
        # real page count; init to start_page so the loop body always runs at
        # least once (it gets overwritten by the API's count_page after fetch).
        total_pages_api = max(1, start_page)
        pages_processed = 0

        # Incremental runs stop on a date boundary, not only on "a page of
        # duplicates": rows written before the v2 migration carry Persian-digit
        # Jalali dates, so their content_hash never matches the normalized v2
        # hash and the duplicate check alone walked all 31k pages.
        baseline_jalali: str | None = None
        if not backfill and not fixed_params:
            from sqlalchemy import func as sa_func
            from sqlalchemy import select as sa_select

            latest = await session.scalar(
                sa_select(sa_func.max(CodalAnnouncementModel.gregorian_date))
            )
            if latest is not None:
                import jdatetime

                baseline_jalali = jdatetime.date.fromgregorian(date=latest).strftime("%Y-%m-%d")

        while current_page <= total_pages_api:
            iter_start = time.monotonic()

            result = await client.fetch(
                BrsApiEndpoints.CODAL_ANNOUNCEMENT,
                params={**fixed_params, "page": str(current_page)},
            )

            if not result.success:
                elapsed_ms = (time.monotonic() - start_time) * 1000
                outcome = _fetch_outcome(result)
                await sync_log.record(
                    endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
                    category=BrsApiEndpoints.CODAL_ANNOUNCEMENT.category.value,
                    status="error",
                    error_message=result.error,
                    duration_ms=elapsed_ms,
                    params={"page": str(current_page), "backfill": str(backfill)},
                    outcome=outcome,
                )
                await session.commit()
                return SyncReport(
                    endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
                    success=False,
                    outcome=outcome,
                    error=result.error,
                    duration_ms=elapsed_ms,
                )

            brs_resp: BrsApiResponse = result.value
            try:
                parsed = CodalParser.parse(brs_resp.data)
                if parsed.get("page", current_page) != current_page:
                    raise ValueError("Codal response page differs from requested page")
                if "date_field" in parsed and parsed["date_field"] != (date_field or "date_send"):
                    raise ValueError("Codal response date field differs from requested field")
            except Exception as exc:
                # One unreadable page must not escape the paged backfill: record
                # it so the dashboard shows a parse_error with its code.
                elapsed_ms = (time.monotonic() - start_time) * 1000
                parse_message = _parse_error_message(exc)
                logger.exception("Parse error for Codal page %s", current_page)
                await sync_log.record(
                    endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
                    category=BrsApiEndpoints.CODAL_ANNOUNCEMENT.category.value,
                    status="error",
                    error_message=parse_message,
                    duration_ms=elapsed_ms,
                    params={"page": str(current_page), "backfill": str(backfill)},
                    outcome="parse_error",
                )
                await session.commit()
                return SyncReport(
                    endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
                    success=False,
                    outcome="parse_error",
                    error=parse_message,
                    duration_ms=elapsed_ms,
                )

            count_page = max(int(parsed.get("count_page") or 0), 0)

            # First page tells us how many pages exist
            if current_page == start_page:
                total_pages_api = count_page
                if max_pages:
                    total_pages_api = min(total_pages_api, start_page + max_pages - 1)

            records: list[dict[str, Any]] = parsed.get("announcements", [])
            if records:
                records = await self._attach_codal_instrument_refs(session, records)

            # Stop early when the newest announcement on this page is already
            # older than the requested cutoff (pages are newest-first).
            if stop_date and records:
                page_dates = [_normalize_codal_date(r.get("date_publish", "")) for r in records]
                valid_dates = [d for d in page_dates if len(d) == 10]
                if valid_dates and max(valid_dates) < stop_date:
                    logger.info(
                        "Codal reached stop_date %s at page %d — stopping",
                        stop_date,
                        current_page,
                    )
                    break

            # Incremental baseline stop: once a page's newest announcement is
            # not newer than what the DB already had before this run, we have
            # caught up. This replaces relying on content_hash equality, which
            # legacy Persian-digit rows can never satisfy.
            if not backfill and baseline_jalali and records:
                from brsapi.parsers.codal import normalize_jalali_date

                baseline_dates = [
                    normalize_jalali_date(r.get("date_publish", "")) for r in records
                ]
                valid_baseline = [d for d in baseline_dates if len(d) == 10]
                if valid_baseline and max(valid_baseline) < baseline_jalali:
                    logger.info(
                        "Codal incremental sync reached the pre-run baseline %s at page %d — stopping",
                        baseline_jalali,
                        current_page,
                    )
                    break

            inserted = 0
            new_on_page = 0
            if records:
                try:
                    # ``bulk_insert`` cannot report a true count for
                    # ON CONFLICT DO NOTHING (asyncpg gives no rowcount), so it
                    # returns ``attempted``. The incremental stop depends on
                    # knowing whether this page brought anything new — check the
                    # existing content hashes explicitly.
                    hashes = [r.get("content_hash") for r in records if r.get("content_hash")]
                    if hashes:
                        from sqlalchemy import select as sa_sel

                        seen_rows = await session.execute(
                            sa_sel(CodalAnnouncementModel.content_hash).where(
                                CodalAnnouncementModel.content_hash.in_(hashes)
                            )
                        )
                        seen = {row[0] for row in seen_rows}
                        new_on_page = sum(1 for h in hashes if h not in seen)
                    else:
                        new_on_page = len(records)
                    inserted = await repo.bulk_insert(records)
                    await session.commit()
                except Exception as exc:
                    await session.rollback()
                    elapsed_ms = (time.monotonic() - start_time) * 1000
                    await sync_log.record(
                        endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
                        category=BrsApiEndpoints.CODAL_ANNOUNCEMENT.category.value,
                        status="error",
                        error_message=f"DBError: {exc}",
                        items_count=len(records),
                        duration_ms=elapsed_ms,
                        params={"page": str(current_page), "backfill": str(backfill)},
                        outcome="storage_error",
                    )
                    await session.commit()
                    return SyncReport(
                        endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
                        success=False,
                        outcome="storage_error",
                        error=f"DBError: {exc}",
                        duration_ms=elapsed_ms,
                    )

            total_inserted += new_on_page
            pages_processed += 1

            # Let the caller persist a checkpoint after every page (resumable
            # long backfills). Best-effort: failures are logged, not fatal.
            if on_page_processed is not None:
                try:
                    await on_page_processed(current_page, total_inserted)
                except Exception:
                    logger.warning("Codal on_page_processed callback failed", exc_info=True)

            logger.info(
                "Codal page %d/%d processed (new %d, attempted %d/%d)",
                current_page,
                total_pages_api,
                new_on_page,
                inserted,
                len(records),
            )

            # Incremental sync stop condition: a full page of duplicates means
            # we've caught up with existing data.
            if not backfill and new_on_page == 0 and len(records) > 0:
                logger.info("Codal incremental sync reached existing data at page %d.", current_page)
                break

            # If there are no records at all, there is nothing more to fetch.
            if len(records) == 0:
                break

            current_page += 1

            # Respect rate limit: 2 req / 10s => sleep ~5.1s between pages
            elapsed_iter = time.monotonic() - iter_start
            sleep_time = max(0.0, 5.1 - elapsed_iter)
            if current_page <= total_pages_api and sleep_time > 0:
                await asyncio.sleep(sleep_time)

        duration_ms = (time.monotonic() - start_time) * 1000
        # An incremental run that inserts nothing only means the DB was already
        # current; that is "empty", not a failure.
        outcome = "success" if total_inserted else "empty"
        await sync_log.record(
            endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
            category=BrsApiEndpoints.CODAL_ANNOUNCEMENT.category.value,
            status="success",
            items_count=total_inserted,
            duration_ms=duration_ms,
            params={
                "pages_processed": str(pages_processed),
                "backfill": str(backfill),
                "start_page": str(start_page),
            },
            outcome=outcome,
        )
        await session.commit()

        return SyncReport(
            endpoint=BrsApiEndpoints.CODAL_ANNOUNCEMENT.path,
            success=True,
            outcome=outcome,
            items_count=total_inserted,
            duration_ms=duration_ms,
        )

    # ── Bulk sync ──────────────────────────────────

    async def sync_all(self, session: AsyncSession) -> list[SyncReport]:
        """
        Run all available sync operations in sequence (respecting rate limits).

        Returns a list of ``SyncReport`` for each operation.
        """
        reports: list[SyncReport] = []
        operations = [
            ("TSETMC Symbols (types 1-5)", lambda: self.sync_all_symbols_by_types(session)),
            ("TSETMC Index", lambda: self.sync_index(session, "1")),
            ("TSETMC Index (Farabours)", lambda: self.sync_index(session, "2")),
            ("TSETMC Options", lambda: self.sync_options(session)),
            ("IME Futures", lambda: self.sync_ime_futures(session)),
            ("IME Options", lambda: self.sync_ime_options(session)),
            ("IME Certificates", lambda: self.sync_ime_certificates(session)),
            ("IME Funds", lambda: self.sync_ime_funds(session)),
            ("Commodities", lambda: self.sync_commodities(session)),
            ("Crypto", lambda: self.sync_crypto(session)),
            ("Gold/Currency (combined)", lambda: self.sync_gold_currency(session)),
            # Codal is intentionally excluded from sync_all() because the
            # Announcement endpoint is paginated (~610k items, 20/page).
            # Use sync_codal(session) directly or a dedicated paginator.
        ]
        for name, op in operations:
            logger.info("Starting sync: %s", name)
            try:
                # WS1: per-operation timeout so a single hanging fetch cannot
                # stall all 11 operations indefinitely.
                result = await asyncio.wait_for(op(), timeout=SYNC_OP_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.warning(
                    "Sync operation timed out after %.0fs: %s",
                    SYNC_OP_TIMEOUT_SECONDS,
                    name,
                )
                result = SyncReport(
                    endpoint=name,
                    success=False,
                    error=f"operation timed out after {SYNC_OP_TIMEOUT_SECONDS:.0f}s",
                    outcome="timeout",
                )
            except Exception as exc:
                # One failing provider must not abort the independent ones
                # (audit DS-07); record it as a failed report and continue.
                logger.exception("Sync operation failed: %s", name)
                result = SyncReport(
                    endpoint=name,
                    success=False,
                    error=f"{type(exc).__name__}: {exc}",
                    outcome="source_error",
                )
            if isinstance(result, list):
                # Combined endpoints return multiple reports
                reports.extend(result)
            else:
                reports.append(result)
            # Brief delay between categories to avoid rate-limit bursts
            await asyncio.sleep(SYNC_ALL_INTER_OP_DELAY_SECONDS)
        # Invalidate in-process market aggregates so the next widget poll
        # refetches from the just-synced snapshot cycle instead of serving a
        # stale cache hit (_AGG_CACHE, 300s TTL, apps/api/endpoints/market.py).
        try:
            from core.agg_invalidation import new_agg_token, publish_agg_token

            await publish_agg_token(new_agg_token())
        except Exception:  # noqa: BLE001 — cache invalidation must not fail a sync
            logger.exception("Market aggregate cache invalidation failed")
        return reports

    async def health(self) -> dict[str, Any]:
        """Check the health of the BrsApi connection."""
        client = await self._ensure_client()
        return await client.health()
