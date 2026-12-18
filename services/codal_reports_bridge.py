"""Bridge BrsApi v2 Codal announcements into the domain ``codal_reports`` table.

The BrsApi sync writes ``brsapi_codal_announcements`` while the ``/codal`` UI
(and the freshness monitor) read ``codal_reports``. Before this bridge the UI
stayed frozen on whatever was imported from Excel/CSV even though the API feed
was current. This module upserts recent announcements into ``codal_reports``
with a stable id, so re-running it is idempotent.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from brsapi.models.codal import CodalAnnouncementModel
from brsapi.parsers.codal import normalize_jalali_date
from core.database import AsyncSession, or_, pg_insert, select, text
from core.logging import get_logger
from models.codal import CodalReportModel

logger = get_logger(__name__)

# Title → report_type. Ordered: first match wins.
_REPORT_TYPE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"فعالیت\s*ماهانه"), "monthly_activity"),
    (re.compile(r"صورت\s*های?\s*مالی|صورتهای\s*مالی"), "financial_statements"),
    (re.compile(r"افزایش\s*سرمایه"), "capital_increase"),
    (re.compile(r"مجمع"), "general_meeting"),
    (re.compile(r"هیئت\s*مدیره"), "board_report"),
    (re.compile(r"اطلاعات\s*با\s*اهمیت"), "important_info"),
    (re.compile(r"توقف|بازگشایی"), "trading_status"),
)

_FISCAL_YEAR_RE = re.compile(r"\b(1[34]\d{2})\b")
_PERIOD_RE = re.compile(r"دوره\s+(\d+)\s*(ماهه|ماه|روزه|ساله)")
_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_BATCH_SIZE = 500


def _truncate(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:limit]


def _report_type(title: str | None) -> str:
    text = title or ""
    for pattern, label in _REPORT_TYPE_PATTERNS:
        if pattern.search(text):
            return label
    return "announcement"


def _fiscal_year(title: str | None, publish_date: str | None) -> str | None:
    match = _FISCAL_YEAR_RE.search((title or "").translate(_PERSIAN_DIGITS))
    if match:
        return match.group(1)
    # Jalali publish date starts with the fiscal year of the filing.
    if publish_date and re.fullmatch(r"1[34]\d{2}-\d{2}-\d{2}", publish_date):
        return publish_date[:4]
    return None


def _period(title: str | None) -> str | None:
    match = _PERIOD_RE.search(title or "")
    if not match:
        return None
    return f"{match.group(1)} {match.group(2)}"


def _report_id(announcement: CodalAnnouncementModel) -> str:
    """Stable 24-char id so the upsert stays idempotent across runs."""
    payload = "|".join(
        [
            announcement.symbol or "",
            announcement.code or "",
            normalize_jalali_date(announcement.date_publish),
            announcement.time_publish or "",
            announcement.title or "",
            announcement.link or "",
        ]
    )
    return "cod_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _to_report(announcement: CodalAnnouncementModel) -> dict[str, Any]:
    publish_date = normalize_jalali_date(
        announcement.date_publish or announcement.date_send
    )
    return {
        "id": _report_id(announcement),
        "instrument_id": announcement.instrument_id,
        "symbol": _truncate(announcement.symbol, 50),
        "company_name": _truncate(announcement.company_name, 200),
        "isin": None,
        "report_type": _report_type(announcement.title),
        "fiscal_year": _fiscal_year(announcement.title, publish_date),
        "period": _period(announcement.title),
        "audit_status": announcement.audit_status or None,
        "publish_date": _truncate(publish_date, 20),
        "attachment_url": _truncate(
            announcement.link_attachment
            or announcement.link_pdf
            or announcement.link,
            2000,
        ),
        "summary": _truncate(announcement.title, 2000),
        "data_source": "brsapi",
    }


async def _normalize_legacy_report_dates(session: AsyncSession) -> int:
    """Rewrite legacy Jalali dates stored with Persian digits or slashes.

    Rows imported before the v2 feed used ``۱۴۰۵/۰۹/۰۳``. Text ordering and
    range filters treat those as a different universe from ``1405-09-03``, so
    stale rows floated to the top of the UI. The UPDATE also fires the
    dual-date trigger, refreshing ``gregorian_date``.
    """
    result = await session.execute(
        text(
            """
            UPDATE codal_reports
               SET publish_date = replace(
                       translate(publish_date, '۰۱۲۳۴۵۶۷۸۹', '0123456789'),
                       '/', '-'
                   )
             WHERE publish_date ~ '[۰-۹]' OR publish_date LIKE '%/%'
            """
        )
    )
    return int(result.rowcount or 0)


async def sync_announcements_to_reports(
    session: AsyncSession,
    *,
    days: int = 45,
    limit: int = 5000,
) -> int:
    """Upsert recent Codal announcements into ``codal_reports``.

    Args:
        session: Async DB session (committed by the caller).
        days: Look-back window in days, applied to the Gregorian publish date
            (filled by the DB dual-date trigger) with a created_at fallback.
        limit: Maximum announcements to bridge per call.

    Returns:
        Number of rows upserted (inserted or refreshed).
    """
    cutoff_date = date.today() - timedelta(days=days)
    recent_insert = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)

    try:
        normalized = await _normalize_legacy_report_dates(session)
        if normalized:
            logger.info("Codal bridge: normalized %d legacy report dates", normalized)
    except Exception:
        await session.rollback()
        logger.warning("Codal bridge: legacy date normalization failed", exc_info=True)

    # Incremental bridge: re-upsert only from the newest report date already in
    # the table (same day, to refresh intraday edits) instead of the whole
    # 45-day window on every 30-minute run. A 2-day created_at fallback keeps
    # rows with unparseable publish dates from being missed.
    latest_report_date = (
        await session.execute(text("SELECT MAX(gregorian_date) FROM codal_reports"))
    ).scalar()
    if latest_report_date is not None:
        cutoff_date = max(cutoff_date, latest_report_date)
        recent_insert = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2)

    stmt = (
        select(CodalAnnouncementModel)
        .where(
            or_(
                CodalAnnouncementModel.gregorian_date >= cutoff_date,
                CodalAnnouncementModel.created_at >= recent_insert,
            )
        )
        .order_by(
            CodalAnnouncementModel.gregorian_date.desc().nulls_last(),
            CodalAnnouncementModel.id.desc(),
        )
        .limit(limit)
    )
    announcements = (await session.execute(stmt)).scalars().all()
    if not announcements:
        return 0

    records = [_to_report(a) for a in announcements]
    # Drop exact duplicates (same stable id) before the batch; ON CONFLICT
    # cannot update the same row twice in one statement.
    by_id: dict[str, dict[str, Any]] = {r["id"]: r for r in records}
    records = list(by_id.values())

    upserted = 0
    for start in range(0, len(records), _BATCH_SIZE):
        batch = records[start : start + _BATCH_SIZE]
        stmt_ins = pg_insert(CodalReportModel).values(batch)
        update_cols = {
            col: getattr(stmt_ins.excluded, col)
            for col in (
                "instrument_id",
                "symbol",
                "company_name",
                "report_type",
                "fiscal_year",
                "period",
                "audit_status",
                "publish_date",
                "attachment_url",
                "summary",
                "data_source",
            )
        }
        await session.execute(
            stmt_ins.on_conflict_do_update(
                index_elements=[CodalReportModel.id],
                set_=update_cols,
            )
        )
        upserted += len(batch)

    await session.commit()
    logger.info(
        "Codal bridge: %d announcements upserted into codal_reports (since %s)",
        upserted,
        cutoff_date.isoformat(),
    )
    return upserted
