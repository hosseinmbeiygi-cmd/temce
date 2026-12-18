"""Regression tests for the DbRepository upsert path.

The old ``save`` always INSERTed, so updating an existing entity (fund sync,
imports re-runs) died with a duplicate-key error. These tests pin the Postgres
upsert behaviour and the non-Postgres fallback without touching a database.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base
from repositories.db_base import DbRepository


class _WidgetModel(Base):
    __tablename__ = "widgets_test"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    untouched: Mapped[str | None] = mapped_column(String(50), nullable=True)


class _Widget:
    def __init__(self, id: str, name: str) -> None:
        self.id = id
        self.name = name


class _WidgetRepo(DbRepository):
    model_class = _WidgetModel

    def _to_domain(self, orm):
        return _Widget(id=orm.id, name=orm.name)

    def _to_orm(self, entity):
        # Deliberately sets only id+name: "untouched" must survive an upsert.
        return _WidgetModel(id=entity.id, name=entity.name)


def _session(dialect: str = "postgresql") -> MagicMock:
    session = MagicMock()
    session.bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect))
    session.execute = AsyncMock()
    session.flush = AsyncMock()
    session.add = MagicMock()
    session.merge = AsyncMock(side_effect=lambda orm: orm)
    session.get = AsyncMock(
        return_value=_WidgetModel(id="w-1", name="updated", untouched="keep")
    )
    return session


def test_save_uses_upsert_on_postgres_and_preserves_unset_columns() -> None:
    import asyncio

    session = _session("postgresql")
    repo = _WidgetRepo(session)

    result = asyncio.run(repo.save(_Widget("w-1", "updated")))

    assert result.success
    session.add.assert_not_called()
    session.execute.assert_awaited_once()
    stmt = session.execute.await_args.args[0]
    compiled = str(stmt.compile(dialect=__import__("sqlalchemy").dialects.postgresql.dialect()))
    assert "ON CONFLICT" in compiled.upper()
    # Only the converter's columns are in the statement; the untouched column
    # is not overwritten with NULL.
    assert "untouched" not in compiled
    assert result.value.name == "updated"


def test_save_falls_back_to_merge_off_postgres() -> None:
    import asyncio

    session = _session("sqlite")
    repo = _WidgetRepo(session)

    result = asyncio.run(repo.save(_Widget("w-1", "updated")))

    assert result.success
    session.merge.assert_awaited_once()
    session.execute.assert_not_awaited()


def test_save_without_primary_key_uses_legacy_insert() -> None:
    import asyncio

    session = _session("postgresql")

    class _WidgetNoIdRepo(_WidgetRepo):
        def _to_orm(self, entity):
            # No id attribute at all — the upsert cannot target a row.
            return _WidgetModel(name=entity.name)

    result = asyncio.run(_WidgetNoIdRepo(session).save(_Widget("", "new")))

    assert result.success
    session.add.assert_called_once()
    session.execute.assert_not_awaited()
