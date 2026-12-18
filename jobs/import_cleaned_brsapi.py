"""Plan and import the cleaned, offline BrsApi export.

The command is intentionally plan-only unless an operator explicitly selects
an isolated target. Intraday exports use the additive ``source_key`` schema
contract from migration 0142; an environment must apply that migration before
the execute path is allowed to write them.
"""

from __future__ import annotations

# When invoked as ``python jobs/import_cleaned_brsapi.py``, Python puts the
# ``jobs`` directory ahead of the standard library.  That directory contains
# ``types.py``; move the repository root to the front before importing stdlib
# modules so ``types`` resolves to Python's own module.
if __package__ in {None, ""}:
    import os
    import sys

    _BOOTSTRAP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path[0] = _BOOTSTRAP_ROOT

import argparse
import asyncio
import json
import os
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import text

from brsapi.models import CandlestickModel, IntradayTradeModel
from brsapi.models.tsetmc import build_intraday_source_key
from core.time.market_dates import parse_market_date
from jobs.audit_brsapi_ingestion import _validate_candle, _validate_trade
from repositories.bulk import BulkWriteResult, bulk_upsert


@dataclass(frozen=True, slots=True)
class CleanedImportPlan:
    candlestick_files: int
    candlestick_rows: int
    intraday_files: int
    intraday_rows: int
    intraday_importable: bool
    intraday_blocker: str | None


_INTRADAY_NAME_RE = re.compile(
    r"_(?:\d+_)?(?P<symbol>.+)_(?P<trade_date>\d{4}-\d{2}-\d{2})_"
    r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.json$",
    re.IGNORECASE,
)
_REPO_ROOT = Path(__file__).resolve().parents[1]
_CANONICAL_CLEANED_ROOT = (_REPO_ROOT / "data" / "brsapi_cleaned").resolve()


def assert_cleaned_import_root(root: str | Path) -> Path:
    """Require writes to originate from the audited cleaned-data directory."""
    resolved = Path(root).resolve()
    if resolved != _CANONICAL_CLEANED_ROOT:
        raise ValueError(
            "refusing import: root must be the canonical data/brsapi_cleaned directory"
        )
    if not resolved.is_dir():
        raise FileNotFoundError(f"cleaned BrsApi directory does not exist: {resolved}")
    return resolved


async def assert_import_schema_ready(session: Any) -> None:
    """Fail closed unless the target database has the importer schema head."""
    result = await session.execute(text("SELECT version_num FROM alembic_version"))
    revisions = {str(version) for version in result.scalars().all()}
    if "0143" not in revisions:
        raise RuntimeError("refusing import: database schema must be at migration 0143")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid cleaned JSON: {path}: {type(exc).__name__}") from exc


def _is_candlestick(path: Path) -> bool:
    lowered = "/".join(part.lower() for part in path.parts)
    return "candlestick" in lowered and "manifest" not in path.name.lower()


def _is_intraday(path: Path) -> bool:
    return "intraday" in "/".join(part.lower() for part in path.parts) and "manifest" not in path.name.lower()


def iter_candlestick_rows(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield validated database rows from one cleaned candle payload."""
    source = Path(path)
    payload = _read_json(source)
    if not isinstance(payload, dict):
        raise ValueError(f"candlestick payload must be an object: {source}")
    symbol = str(payload.get("l18") or "").strip()
    if not symbol:
        raise ValueError(f"candlestick payload has no symbol: {source}")
    candle_type = str(payload.get("type") or "1")
    candles = payload.get("candle_daily_adjusted") or payload.get("candlestick") or payload.get("candles")
    if not isinstance(candles, list):
        raise ValueError(f"candlestick payload has no candle list: {source}")
    for index, candle in enumerate(candles):
        reason = _validate_candle(candle)
        if reason:
            raise ValueError(f"unclean candle at {source} index {index}: {reason}")
        assert isinstance(candle, dict)
        raw_date = str(candle["date"]).strip()
        yield {
            "symbol": symbol,
            "date": raw_date,
            "time": candle.get("time"),
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "close": float(candle["close"]),
            "volume": int(candle.get("volume", 0)),
            "count": int(candle["count"]) if candle.get("count") is not None else None,
            "candle_type": candle_type,
            "shamsi_date": raw_date.replace("/", "-"),
        }


def _intraday_file_metadata(path: Path) -> tuple[str, str]:
    match = _INTRADAY_NAME_RE.search(path.name)
    if match is None:
        raise ValueError(
            "intraday filename must contain symbol, Jalali trade date, and "
            f"fetch timestamp: {path.name}"
        )
    symbol = match.group("symbol").strip()
    trade_date = match.group("trade_date")
    parsed = parse_market_date(trade_date)
    if parsed is None or parsed.shamsi_date != trade_date:
        raise ValueError(f"invalid Jalali trade date in intraday filename: {path.name}")
    return symbol, parsed.shamsi_date


def iter_intraday_rows(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield validated, replay-safe rows from one cleaned transaction export."""
    source = Path(path)
    payload = _read_json(source)
    if not isinstance(payload, list):
        raise ValueError(f"intraday payload must be a list: {source}")
    symbol, trade_date = _intraday_file_metadata(source)
    parsed_date = parse_market_date(trade_date)
    assert parsed_date is not None
    for ordinal, record in enumerate(payload, start=1):
        reason = _validate_trade(record)
        if reason:
            raise ValueError(f"unclean intraday row at {source} index {ordinal - 1}: {reason}")
        assert isinstance(record, dict)
        raw_row = record.get("row")
        try:
            row = int(raw_row) if raw_row is not None else None
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid intraday row number at {source} index {ordinal - 1}") from exc
        yield {
            "symbol": symbol,
            "row": row or ordinal,
            "time": str(record["time"]),
            "volume": int(record["volume"]),
            "price": float(record["price"]),
            "canceled": bool(record.get("canceled", False)),
            "trade_date": trade_date,
            "gregorian_date": parsed_date.gregorian_date,
            "source_key": build_intraday_source_key(
                symbol=symbol,
                trade_date=trade_date,
                row=row,
                fallback_ordinal=ordinal,
            ),
        }


def build_cleaned_import_plan(root: str | Path) -> CleanedImportPlan:
    """Count importable data without opening a database or mutating files."""
    source = Path(root).resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"cleaned BrsApi directory does not exist: {source}")
    candle_files = 0
    candle_rows = 0
    intraday_files = 0
    intraday_rows = 0
    for path in sorted(source.rglob("*.json")):
        if _is_candlestick(path):
            candle_files += 1
            candle_rows += sum(1 for _ in iter_candlestick_rows(path))
        elif _is_intraday(path):
            intraday_files += 1
            intraday_rows += sum(1 for _ in iter_intraday_rows(path))
    return CleanedImportPlan(
        candlestick_files=candle_files,
        candlestick_rows=candle_rows,
        intraday_files=intraday_files,
        intraday_rows=intraday_rows,
        intraday_importable=True,
        intraday_blocker=None,
    )


async def import_cleaned_candlesticks(
    session: Any,
    root: str | Path,
    *,
    batch_size: int = 1000,
) -> BulkWriteResult:
    """Upsert cleaned candles using the table's unique natural key.

    The caller owns the transaction.  This function never commits, drops, or
    deletes data, and it deliberately does not import intraday rows.
    """
    rows: list[dict[str, Any]] = []
    total = BulkWriteResult(attempted=0, written=0, chunks=0, deduplicated=0)
    source = Path(root).resolve()
    for path in sorted(source.rglob("*.json")):
        if not _is_candlestick(path):
            continue
        rows.extend(iter_candlestick_rows(path))
        if len(rows) >= batch_size:
            result = await bulk_upsert(
                session,
                CandlestickModel,
                rows,
                conflict_target=["symbol", "date", "time", "candle_type"],
                on_conflict="update",
            )
            total = BulkWriteResult(
                attempted=total.attempted + result.attempted,
                written=total.written + result.written,
                chunks=total.chunks + result.chunks,
                deduplicated=total.deduplicated + result.deduplicated,
            )
            rows.clear()
    if rows:
        result = await bulk_upsert(
            session,
            CandlestickModel,
            rows,
            conflict_target=["symbol", "date", "time", "candle_type"],
            on_conflict="update",
        )
        total = BulkWriteResult(
            attempted=total.attempted + result.attempted,
            written=total.written + result.written,
            chunks=total.chunks + result.chunks,
            deduplicated=total.deduplicated + result.deduplicated,
        )
    return total


async def import_cleaned_intraday(
    session: Any,
    root: str | Path,
    *,
    batch_size: int = 1000,
) -> BulkWriteResult:
    """Upsert cleaned transactions by the additive ``source_key`` identity."""
    rows: list[dict[str, Any]] = []
    total = BulkWriteResult(attempted=0, written=0, chunks=0, deduplicated=0)
    source = Path(root).resolve()
    for path in sorted(source.rglob("*.json")):
        if not _is_intraday(path):
            continue
        rows.extend(iter_intraday_rows(path))
        if len(rows) >= batch_size:
            result = await bulk_upsert(
                session,
                IntradayTradeModel,
                rows,
                conflict_target=["source_key", "gregorian_date"],
                on_conflict="update",
            )
            total = BulkWriteResult(
                attempted=total.attempted + result.attempted,
                written=total.written + result.written,
                chunks=total.chunks + result.chunks,
                deduplicated=total.deduplicated + result.deduplicated,
            )
            rows.clear()
    if rows:
        result = await bulk_upsert(
            session,
            IntradayTradeModel,
            rows,
            conflict_target=["source_key", "gregorian_date"],
            on_conflict="update",
        )
        total = BulkWriteResult(
            attempted=total.attempted + result.attempted,
            written=total.written + result.written,
            chunks=total.chunks + result.chunks,
            deduplicated=total.deduplicated + result.deduplicated,
        )
    return total


async def _execute(root: Path) -> BulkWriteResult:
    from core.database import session_scope

    cleaned_root = assert_cleaned_import_root(root)
    async with session_scope() as session:
        await assert_import_schema_ready(session)
        candle_result = await import_cleaned_candlesticks(session, cleaned_root)
        trade_result = await import_cleaned_intraday(session, cleaned_root)
        return BulkWriteResult(
            attempted=candle_result.attempted + trade_result.attempted,
            written=candle_result.written + trade_result.written,
            chunks=candle_result.chunks + trade_result.chunks,
            deduplicated=candle_result.deduplicated + trade_result.deduplicated,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Plan or import cleaned BrsApi candles")
    parser.add_argument("--root", default="data/brsapi_cleaned")
    parser.add_argument("--execute", action="store_true", help="write to the explicitly isolated target")
    parser.add_argument("--target-env", default="", help="must be isolated when --execute is used")
    args = parser.parse_args()
    root = Path(args.root)
    plan = build_cleaned_import_plan(root)
    print(json.dumps(asdict(plan), ensure_ascii=False))
    if not args.execute:
        return 0
    assert_cleaned_import_root(root)
    app_env = (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "").lower()
    if args.target_env != "isolated" or os.getenv("TEMCE_IMPORT_TARGET") != "isolated" or app_env in {"prod", "production", "staging"}:
        raise SystemExit("refusing import: require isolated target and TEMCE_IMPORT_TARGET=isolated")
    result = asyncio.run(_execute(root))
    print(json.dumps({"attempted": result.attempted, "written": result.written, "chunks": result.chunks}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
