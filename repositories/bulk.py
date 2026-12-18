"""Bulk INSERT/UPSERT primitives for high-frequency market-data tables.

The repository layer used to write time-series rows one at a time: a
``SELECT`` to discover the natural key, then an ORM ``INSERT`` or ``UPDATE``
per row.  A 50 000-row backfill therefore cost roughly 100 000 round-trips.
This module turns the same work into chunked multi-row statements:

* one ``INSERT ... ON CONFLICT`` per chunk instead of one statement per row,
* no ``LOCK TABLE`` / ``SELECT ... FOR UPDATE`` — PostgreSQL only takes row
  locks on conflicting tuples, so readers and other writers keep working,
* chunk size is derived from the driver bind-parameter ceiling, so a batch
  cannot overflow the wire protocol or degrade into slow ``executemany``,
* duplicate conflict keys inside one batch are collapsed in Python because
  PostgreSQL rejects a statement that touches the same target row twice,
* every identifier is resolved through the SQLAlchemy ``Table``; caller
  strings are never interpolated into SQL.

TimescaleDB note: on a hypertable a unique index (and therefore the
``conflict_target``) must include the partitioning time column.  Pass the
composite key, for example ``("instrument_id", "timestamp", "timeframe")``.
Chunked ``INSERT`` is the right write path for ticks/candles; ``COPY`` is
faster for a one-shot backfill but cannot express ``ON CONFLICT``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from sqlalchemy import Table
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["BulkWriteResult", "bulk_upsert"]

TModel = TypeVar("TModel")

#: Supported conflict strategies.
OnConflict = Literal["update", "nothing"]

#: Conservative bind-parameter ceilings.  asyncpg refuses statements with more
#: than 32 767 parameters; legacy SQLite builds cap at 999 variables.
_PARAM_LIMIT: dict[str, int] = {"postgresql": 32_000, "sqlite": 999}
_DEFAULT_PARAM_LIMIT = 32_000
#: Target row count per statement.  The parameter ceiling still wins for
#: wide rows (``quotes`` has ~25 columns).
DEFAULT_BATCH_ROWS = 1_000


@dataclass(frozen=True, slots=True)
class BulkWriteResult:
    """Outcome of one bulk write.

    Attributes
    ----------
    attempted:
        Rows handed to the writer, after conflict-key de-duplication.
    written:
        Rows the driver reported as inserted or updated.  When a driver
        omits ``rowcount`` (some asyncpg / ``DO NOTHING`` combinations),
        this falls back to ``attempted``; verify persistence with a query
        instead of trusting the counter in that case.
    chunks:
        Number of SQL statements executed.  ``0`` means no rows were given.
    deduplicated:
        Rows removed because they repeated a conflict key in the same batch.
    """

    attempted: int
    written: int
    chunks: int
    deduplicated: int = 0


def _resolve_table(target: type[TModel] | Table) -> Table:
    """Return the ``Table`` behind an ORM class or a Core ``Table``."""
    if isinstance(target, Table):
        return target
    mapper = sa_inspect(target)
    table = getattr(mapper, "local_table", None)
    if not isinstance(table, Table):
        raise TypeError(f"bulk_upsert expects an ORM model or Table, got {target!r}")
    return table


def _dialect_name(session: AsyncSession) -> str:
    """Best-effort dialect lookup that also works for mocked sessions."""
    bind = getattr(session, "bind", None)
    dialect = getattr(bind, "dialect", None)
    if dialect is None:
        sync_session = getattr(session, "sync_session", None)
        dialect = getattr(getattr(sync_session, "bind", None), "dialect", None)
    name = getattr(dialect, "name", "") or ""
    if not name:
        raise RuntimeError(
            "Cannot determine the SQL dialect for a bulk write; pass a session "
            "bound to a real engine"
        )
    return name


def _validate_rows(table: Table, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Copy rows, validate their shape and drop unused default-only columns."""
    if not rows:
        return []
    expected = frozenset(rows[0].keys())
    if not expected:
        raise ValueError("bulk_upsert requires at least one column")
    for index, row in enumerate(rows[1:], start=1):
        if frozenset(row.keys()) != expected:
            raise ValueError(
                "All bulk_upsert rows must contain the same columns; "
                f"row 0 and row {index} disagree"
            )
    unknown = expected.difference(table.c.keys())
    if unknown:
        raise ValueError(f"Unknown column(s) for {table.name}: {sorted(unknown)}")

    copied = [dict(row) for row in rows]
    # An explicit ``None`` bypasses a server default in a Core INSERT (it
    # renders ``NULL``), unlike an ORM insert.  Columns that are NULL in every
    # row and own a default (typically ``created_at``) are omitted so the
    # database fills them in.  Mixed-NULL batches keep the column untouched.
    droppable = [
        name
        for name in expected
        if all(row[name] is None for row in copied)
        and (table.c[name].default is not None or table.c[name].server_default is not None)
    ]
    for row in copied:
        for name in droppable:
            row.pop(name, None)
    if not copied[0]:
        raise ValueError("bulk_upsert requires at least one non-default column")
    return copied


def _deduplicate(
    rows: Sequence[dict[str, Any]], conflict_target: Sequence[str]
) -> tuple[list[dict[str, Any]], int]:
    """Keep the last row per conflict key; NULL keys never conflict."""
    positions: dict[tuple[Any, ...], int] = {}
    kept: list[dict[str, Any]] = []
    removed = 0
    for row in rows:
        key = tuple(row[name] for name in conflict_target)
        if any(value is None for value in key):
            kept.append(row)
            continue
        position = positions.get(key)
        if position is None:
            positions[key] = len(kept)
            kept.append(row)
        else:
            # Last write wins, matching a sequential save loop.
            kept[position] = row
            removed += 1
    return kept, removed


def _chunk_size(column_count: int, dialect: str, requested: int | None) -> int:
    """Largest row count that stays below the dialect bind-parameter limit."""
    if requested is not None and requested <= 0:
        raise ValueError("batch_size must be positive")
    limit = _PARAM_LIMIT.get(dialect, _DEFAULT_PARAM_LIMIT)
    by_params = max(1, limit // max(1, column_count))
    wanted = requested or DEFAULT_BATCH_ROWS
    return max(1, min(wanted, by_params))


def _chunks(rows: Sequence[dict[str, Any]], size: int) -> Iterable[Sequence[dict[str, Any]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _resolve_update_columns(
    table: Table,
    row_columns: Sequence[str],
    conflict_target: Sequence[str],
    requested: Sequence[str] | None,
    preserve_columns: Sequence[str],
) -> list[str]:
    """Columns overwritten by ``ON CONFLICT DO UPDATE``."""
    conflict = set(conflict_target)
    if requested is not None:
        unknown = set(requested).difference(row_columns)
        if unknown:
            raise ValueError(f"update_columns not present in rows: {sorted(unknown)}")
        return [name for name in requested if name not in conflict]
    primary_key = {column.name for column in table.primary_key.columns}
    preserved = set(preserve_columns)
    return [
        name
        for name in row_columns
        if name not in conflict and name not in primary_key and name not in preserved
    ]


def _build_statement(
    dialect: str,
    table: Table,
    chunk: Sequence[dict[str, Any]],
    conflict_target: Sequence[str],
    update_columns: Sequence[str],
    on_conflict: OnConflict,
) -> Any:
    """Compile one dialect-specific multi-row INSERT statement."""
    statement: Any
    if dialect == "postgresql":
        statement = pg_insert(table)
    elif dialect == "sqlite":
        statement = sqlite_insert(table)
    else:
        raise NotImplementedError(f"bulk_upsert does not support dialect {dialect!r}")

    statement = statement.values(list(chunk))
    target = list(conflict_target)
    if on_conflict == "nothing":
        return statement.on_conflict_do_nothing(index_elements=target or None)
    if not update_columns:
        return statement.on_conflict_do_nothing(index_elements=target)
    return statement.on_conflict_do_update(
        index_elements=target,
        set_={name: statement.excluded[name] for name in update_columns},
    )


async def bulk_upsert(
    session: AsyncSession,
    target: type[TModel] | Table,
    rows: Sequence[Mapping[str, Any]],
    *,
    conflict_target: Sequence[str] | None = None,
    update_columns: Sequence[str] | None = None,
    preserve_columns: Sequence[str] = ("created_at",),
    batch_size: int | None = None,
    on_conflict: OnConflict = "update",
) -> BulkWriteResult:
    """Insert or upsert many rows with chunked multi-row statements.

    Parameters
    ----------
    session:
        Async session that owns the transaction.  The function never commits
        or rolls back; run it inside ``core.database.session_scope()`` (or a
        FastAPI dependency built from it) so the batch is atomic with the
        surrounding work.
    target:
        ORM model class or Core ``Table`` to write.
    rows:
        Mappings of **column name** to value.  Every row must use the same
        columns.  Unknown names raise ``ValueError`` before any SQL is sent.
    conflict_target:
        Column(s) of the unique index that defines identity.  Required for
        ``on_conflict="update"`` and optional for ``"nothing"`` (``None``
        means "any constraint").
    update_columns:
        Columns refreshed on conflict.  Defaults to every row column except
        the conflict target, the primary key and ``preserve_columns``.
    preserve_columns:
        Columns never overwritten by the default update set.  ``created_at``
        is preserved so re-ingesting a candle does not rewrite its original
        arrival time.
    batch_size:
        Requested rows per statement.  Capped by the driver bind-parameter
        limit, so a wide table automatically uses smaller chunks.
    on_conflict:
        ``"update"`` (default) refreshes the existing row; ``"nothing"``
        skips duplicates, which is the idempotent insert mode.

    Returns
    -------
    BulkWriteResult
        Counters for logging and ingestion reports.

    Raises
    ------
    ValueError
        Empty/ragged rows, unknown columns, or a missing conflict target.
    NotImplementedError
        Dialect other than PostgreSQL or SQLite.
    """
    if on_conflict not in ("update", "nothing"):
        raise ValueError("on_conflict must be 'update' or 'nothing'")
    if not rows:
        return BulkWriteResult(attempted=0, written=0, chunks=0)

    table = _resolve_table(target)
    cleaned = _validate_rows(table, rows)
    row_columns = list(cleaned[0].keys())

    target_columns = list(conflict_target or ())
    if on_conflict == "update" and not target_columns:
        raise ValueError(
            "bulk_upsert(on_conflict='update') requires conflict_target "
            "(e.g. ['id'] or ['instrument_id', 'date', 'timeframe'])"
        )
    unknown_target = set(target_columns).difference(row_columns)
    if unknown_target:
        raise ValueError(f"conflict_target not present in rows: {sorted(unknown_target)}")

    if on_conflict == "update":
        updates = _resolve_update_columns(
            table, row_columns, target_columns, update_columns, preserve_columns
        )
    else:
        updates = []

    if target_columns:
        cleaned, deduplicated = _deduplicate(cleaned, target_columns)
    else:
        deduplicated = 0

    dialect = _dialect_name(session)
    size = _chunk_size(len(row_columns), dialect, batch_size)
    written = 0
    chunks = 0
    for chunk in _chunks(cleaned, size):
        statement = _build_statement(
            dialect, table, chunk, target_columns, updates, on_conflict
        )
        result = await session.execute(statement)
        chunks += 1
        rowcount = getattr(result, "rowcount", None)
        if isinstance(rowcount, int) and rowcount >= 0:
            written += rowcount
        else:
            # Driver withheld the count; the rows were still sent.
            written += len(chunk)

    return BulkWriteResult(
        attempted=len(cleaned),
        written=written,
        chunks=chunks,
        deduplicated=deduplicated,
    )
