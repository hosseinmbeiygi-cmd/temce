"""Import the external investment-fund registry without touching legacy fund rows.

The registry feed carries a regulatory ``regNo`` but no exchange ticker.  The
registration number is therefore kept as the source-owned identity; ``symbol``
and ``instrument_id`` remain nullable until an exact, verified catalog match is
available.
"""

from __future__ import annotations

import csv
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert

from core.database import AsyncSession
from models.fund_registry import FundRegistryModel


def normalize_registration_no(value: Any) -> str:
    """Normalize the provider's numeric-looking registration number."""
    if value is None or not str(value).strip():
        raise ValueError("registration_no is required")
    text = str(value).strip()
    try:
        number = float(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid registration_no: {value!r}") from exc
    if not number.is_integer() or number < 0:
        raise ValueError(f"invalid registration_no: {value!r}")
    return str(int(number))


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _float(value: Any) -> float | None:
    text = _text(value)
    if text is None or text in {"----", "-", "null", "None"}:
        return None
    try:
        return float(text.replace(",", ""))
    except ValueError as exc:
        raise ValueError(f"invalid numeric value: {value!r}") from exc


def _units(value: Any) -> int | None:
    number = _float(value)
    if number is None:
        return None
    if not number.is_integer() or number < 0:
        raise ValueError(f"invalid units value: {value!r}")
    return int(number)


def _date(value: Any) -> date | None:
    text = _text(value)
    if text is None:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError as exc:
        raise ValueError(f"invalid ISO date: {value!r}") from exc


def parse_fund_registry_row(row: dict[str, Any]) -> dict[str, Any]:
    """Map one CSV row to the additive ``fund_registry`` schema."""
    registration_no = normalize_registration_no(row.get("regNo"))
    fund_name = _text(row.get("fundName"))
    if fund_name is None:
        raise ValueError(f"fundName is required for registration_no={registration_no}")
    return {
        "registration_no": registration_no,
        "symbol": None,
        "instrument_id": None,
        "fund_name": fund_name,
        "fund_name_en": _text(row.get("fundNameEn")),
        "fund_type": _text(row.get("fundType")),
        "nav_redemption": _float(row.get("navRed")),
        "nav_subscription": _float(row.get("navSub")),
        "net_asset": _float(row.get("netAsset")),
        "units": _units(row.get("units")),
        "record_date": _date(row.get("recordDate")),
        "initiation_date": _date(row.get("initiationDate")),
        "manager": _text(row.get("manager")),
        "custodian": _text(row.get("custodian")),
        "guarantor": _text(row.get("guarantor")),
        "portfolio_stock_pct": _float(row.get("portfolioStock")),
        "portfolio_bond_pct": _float(row.get("portfolioBond")),
        "portfolio_cash_pct": _float(row.get("portfolioCash")),
        "return_30d_pct": _float(row.get("day30Return")),
        "return_90d_pct": _float(row.get("day90Return")),
        "return_365d_pct": _float(row.get("day365Return")),
        "estimated_earning_rate": _float(row.get("estimatedEarningRate")),
        "website": _text(row.get("webSite")),
        "source": "fund_registry_csv",
        "raw_payload": dict(row),
    }


def load_fund_registry_csv(path: str | Path) -> list[dict[str, Any]]:
    """Load, validate and deduplicate-check the complete registry file."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        for line_number, raw in enumerate(csv.DictReader(handle), start=2):
            try:
                parsed = parse_fund_registry_row(raw)
            except ValueError as exc:
                raise ValueError(f"line {line_number}: {exc}") from exc
            key = parsed["registration_no"]
            if key in seen:
                raise ValueError(f"duplicate registration_no: {key}")
            seen.add(key)
            rows.append(parsed)
    if not rows:
        raise ValueError("fund registry CSV is empty")
    return rows


async def upsert_fund_registry(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Idempotently upsert source-owned registry rows in one transaction."""
    if not rows:
        return 0
    payload = [dict(row) for row in rows]
    stmt = pg_insert(FundRegistryModel).values(payload)
    update_columns = {
        column.name: getattr(stmt.excluded, column.name)
        for column in FundRegistryModel.__table__.columns
        if column.name not in {"registration_no", "created_at"}
    }
    result = await session.execute(
        stmt.on_conflict_do_update(
            index_elements=[FundRegistryModel.registration_no],
            set_=update_columns,
        )
    )
    await session.commit()
    return int(result.rowcount or 0)
