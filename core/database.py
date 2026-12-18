from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# ── Sanctioned SQL surface for the service layer ────────────────────────────
# import-linter contract: services may not import sqlalchemy directly; the
# allowed doors are ``repositories`` and this module. ``X as X`` marks each
# name as a deliberate re-export for both mypy and ruff.
from sqlalchemy import (
    DateTime as DateTime,
)
from sqlalchemy import (
    Integer as Integer,
)
from sqlalchemy import (
    Select as Select,
)
from sqlalchemy import (
    String as String,
)
from sqlalchemy import (
    Table as Table,
)
from sqlalchemy import (
    Text as Text,
)
from sqlalchemy import (
    and_ as and_,
)
from sqlalchemy import (
    bindparam as bindparam,
)
from sqlalchemy import (
    case as case,
)
from sqlalchemy import (
    cast as cast,
)
from sqlalchemy import (
    desc as desc,
)
from sqlalchemy import (
    func as func,
)
from sqlalchemy import (
    or_ as or_,
)
from sqlalchemy import (
    select as select,
)
from sqlalchemy import (
    text as text,
)
from sqlalchemy import (
    update as update,
)
from sqlalchemy.dialects.postgresql import JSONB as JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert  # noqa: F401 — re-export
from sqlalchemy.engine import CursorResult as CursorResult
from sqlalchemy.exc import IntegrityError as IntegrityError
from sqlalchemy.exc import SQLAlchemyError as SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine as AsyncEngine
from sqlalchemy.ext.asyncio import AsyncSession as AsyncSession
from sqlalchemy.ext.asyncio import async_sessionmaker as async_sessionmaker
from sqlalchemy.ext.asyncio import create_async_engine as create_async_engine
from sqlalchemy.orm import Mapped as Mapped
from sqlalchemy.orm import mapped_column as mapped_column

from core.config import settings
from core.logging import get_logger

logger = get_logger(__name__)

engine: Any = None
async_session_factory: async_sessionmaker[AsyncSession] | None = None

# Read-replica (Q2 P1) — optional, used by read-only endpoints
replica_engine: Any = None
replica_session_factory: async_sessionmaker[AsyncSession] | None = None

# Marker set on the ``Session.info`` of replica-backed sessions.
READONLY_FLAG = "_readonly"

_READONLY_MESSAGE = (
    "write attempted on a read-only (replica) session — route writes to the primary session"
)

# First keyword of a raw SQL string that means "this mutates data".
_WRITE_KEYWORDS = frozenset(
    {
        "insert",
        "update",
        "delete",
        "merge",
        "replace",
        "upsert",
        "truncate",
        "alter",
        "create",
        "drop",
        "grant",
        "revoke",
        "comment",
        "copy",
        "refresh",
    }
)


def _statement_is_write(statement: Any) -> bool:
    """True when a statement handed to ``Session.execute`` mutates data.

    ORM statements carry ``is_insert``/``is_update``/``is_delete`` flags, but a
    Core ``text()`` statement reaches the ORM executor with every flag set to
    ``False``, so the rendered SQL has to be inspected as well.
    """
    if getattr(statement, "is_insert", False):
        return True
    if getattr(statement, "is_update", False):
        return True
    if getattr(statement, "is_delete", False):
        return True

    if isinstance(statement, str):
        sql = statement
    else:
        try:
            sql = str(statement)
        except Exception:  # noqa: BLE001 — an unrenderable statement is not a write
            return False
    head = sql.lstrip().split(None, 1)[0].lower() if sql.strip() else ""
    return head in _WRITE_KEYWORDS


def _install_readonly_session_guard() -> None:
    """Refuse writes on sessions marked with ``READONLY_FLAG`` (CFG-05).

    A read replica that silently accepts a write is worse than no replica at
    all: the change either fails inside the replica or is discarded later,
    while the caller has already been told it succeeded. Attaching the guard to
    the ``Session`` class means every session created after this import is
    covered, including ones built directly by background jobs.
    """
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    @event.listens_for(Session, "before_flush")
    def _block_flush(session: Any, _flush_context: Any, _instances: Any) -> None:
        if not session.info.get(READONLY_FLAG):
            return
        if session.new or session.dirty or session.deleted:
            raise RuntimeError(_READONLY_MESSAGE)

    @event.listens_for(Session, "do_orm_execute")
    def _block_raw_write(state: Any) -> None:
        if not state.session.info.get(READONLY_FLAG):
            return
        if _statement_is_write(state.statement):
            raise RuntimeError(_READONLY_MESSAGE)


_install_readonly_session_guard()


def _get_pool_config(url: str | None = None) -> dict[str, Any]:
    use_url = url or settings.database_url
    is_sqlite = use_url.startswith("sqlite")
    if is_sqlite:
        from sqlalchemy import NullPool

        return {"poolclass": NullPool}
    return {
        "pool_size": settings.database_pool_size,
        "max_overflow": settings.database_max_overflow,
        # Fail a saturated request instead of letting it queue forever.
        "pool_timeout": settings.database_pool_timeout,
        # Recycle before a pooler/failover can hand back a dead socket.
        "pool_recycle": settings.database_pool_recycle,
        # Detect server-side disconnects before handing the connection out.
        "pool_pre_ping": True,
        # LIFO keeps the hot connections hot and lets idle ones age out.
        "pool_use_lifo": True,
    }


_init_lock = asyncio.Lock()


async def _probe(pool: AsyncEngine) -> None:
    async with asyncio.timeout(8), pool.begin() as conn:
        await conn.execute(text("SELECT 1"))


async def init_database() -> None:
    if async_session_factory is not None:
        return
    async with _init_lock:
        if async_session_factory is None:
            await _initialize_pools()


async def _initialize_pools() -> None:
    global engine, async_session_factory, replica_engine, replica_session_factory
    # Ensure the local data directory exists
    Path(settings.data_dir).mkdir(parents=True, exist_ok=True)

    url = settings.database_url_async
    is_sqlite = url.startswith("sqlite")

    # Try primary database (PostgreSQL); provide helpful error if unreachable
    if is_sqlite:
        logger.error(
            "Database is set to SQLite. "
            "This should be changed to PostgreSQL by editing the .env file or "
            "overriding the database_url setting. "
            "Set the DATABASE_URL in your .env file (e.g. postgresql+asyncpg://user:pass@localhost:5432/dbname) "
            "in your .env file to use PostgreSQL."
        )
        raise RuntimeError(
            "SQLite cannot be used. Set the DATABASE_URL in your .env file (e.g. postgresql+asyncpg://user:pass@localhost:5432/dbname) "
            "in your .env file. Note: PostgreSQL must be running on localhost:5432."
        )

    primary = create_async_engine(url, echo=settings.database_echo, **_get_pool_config(url))
    replica = None
    try:
        await _probe(primary)
        if settings.database_auto_create_tables:
            if settings.environment in {"production", "staging"}:
                raise RuntimeError("DATABASE_AUTO_CREATE_TABLES is not allowed in production/staging")
            import models  # noqa: F401
            from models.base import Base

            async with primary.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

        replica_url = settings.database_replica_url_async
        if settings.database_replica_enabled and replica_url:
            try:
                replica = create_async_engine(replica_url, echo=settings.database_echo, **_get_pool_config(replica_url))
                await _probe(replica)
            except Exception:
                logger.warning("Read replica unavailable, using primary")
                if replica is not None:
                    await replica.dispose()
                    replica = None
    except BaseException:
        await primary.dispose()
        if replica is not None:
            await replica.dispose()
        raise

    engine = primary
    replica_engine = replica
    replica_session_factory = async_sessionmaker(replica, expire_on_commit=False) if replica is not None else None
    async_session_factory = async_sessionmaker(primary, class_=AsyncSession, expire_on_commit=False)
    logger.info("Database connected: %s", url.split("@")[-1] if "@" in url else url)


@asynccontextmanager
async def session_scope(*, readonly: bool = False) -> AsyncIterator[AsyncSession]:
    """Open one request/unit-of-work transaction and close it safely.

    The session is committed exactly once on normal exit and rolled back on
    any exception (including ``asyncio.CancelledError``).  FastAPI dependencies
    should wrap this context manager rather than copying the commit/rollback
    dance: an async generator that merely forwards another async generator
    with ``async for`` does not receive the handler exception via ``athrow``,
    so its rollback branch never runs.

    ``readonly=True`` marks the session for the replica guard and skips the
    final commit; read transactions are rolled back on close, which releases
    the snapshot without a needless COMMIT round-trip.
    """
    if async_session_factory is None:
        await init_database()
    factory = (
        replica_session_factory
        if readonly and replica_session_factory is not None
        else async_session_factory
    )
    assert factory is not None
    async with factory() as session:
        if readonly:
            # Marked so the session-level guard rejects any write that reaches
            # this session — a read handler must never mutate data.
            session.info[READONLY_FLAG] = True
        try:
            yield session
        except BaseException:
            await session.rollback()
            raise
        else:
            if not readonly:
                await session.commit()


async def get_replica_session() -> AsyncGenerator[AsyncSession, None]:
    """Yield a replica session if available, else primary. For read-only endpoints."""
    async with session_scope(readonly=True) as session:
        yield session


async def close_database() -> None:
    global engine, async_session_factory, replica_engine, replica_session_factory
    for eng in (engine, replica_engine):
        if eng is not None:
            with contextlib.suppress(Exception):
                await eng.dispose()
    engine = None
    async_session_factory = None
    replica_engine = None
    replica_session_factory = None


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    if async_session_factory is None:
        await init_database()
    assert async_session_factory is not None
    async with async_session_factory() as session:
        try:
            yield session
            await session.commit()
        except GeneratorExit:
            # An abandoned ``async for session in get_session()`` (early break
            # or an exception in the loop body) closes the generator with
            # GeneratorExit instead of Exception; it must still roll back.
            await session.rollback()
            raise
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
