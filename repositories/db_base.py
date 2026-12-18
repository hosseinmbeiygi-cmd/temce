from __future__ import annotations

import inspect
from collections.abc import Sequence
from typing import Any, Generic, Literal, TypeVar

from sqlalchemy import func as sa_func
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.ids import new_id
from core.logging import get_logger
from core.result import PaginatedResult, Result
from repositories.bulk import BulkWriteResult, bulk_upsert

TDomain = TypeVar("TDomain")
TModel = TypeVar("TModel")

logger = get_logger(__name__)


class DbRepository(Generic[TDomain, TModel]):
    model_class: type[TModel] = None  # type: ignore

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, id: str) -> Result[TDomain]:
        stmt = select(self.model_class).where(self.model_class.id == id)  # type: ignore
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return Result.fail(f"{self.model_class.__name__} {id} not found")
        return Result.ok(self._to_domain(row))

    async def save(self, entity: TDomain) -> Result[TDomain]:
        """Insert the entity, or update the existing row with the same PK.

        The previous implementation always called ``session.add`` — an INSERT.
        Any update path (e.g. ``FundService.update_from_brsapi`` saving an
        existing fund, or imports re-running over known rows) therefore died
        with a duplicate-key error instead of updating. This is a true upsert:
        only the attributes the domain→ORM converter actually set are written,
        so columns owned by other flows (discovered_at, last_synced_at, …) are
        preserved.
        """
        orm = self._to_orm(entity)
        values = self._orm_to_row(orm)
        pk_columns = [col.name for col in self.model_class.__table__.primary_key.columns]  # type: ignore[attr-defined]
        if not values or any(col not in values for col in pk_columns):
            # No usable primary key — keep the legacy insert so the DB raises
            # a precise error instead of silently writing a partial row.
            self.session.add(orm)
            await self.session.flush()
            return Result.ok(self._to_domain(orm))

        dialect = getattr(getattr(self.session, "bind", None), "dialect", None)
        dialect_name = getattr(dialect, "name", "")

        if dialect_name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            stmt = pg_insert(self.model_class).values(**values)  # type: ignore[arg-type]
            update_columns = {
                column: getattr(stmt.excluded, column)
                for column in values
                if column not in pk_columns
            }
            conflict = (
                stmt.on_conflict_do_update(index_elements=pk_columns, set_=update_columns)
                if update_columns
                else stmt.on_conflict_do_nothing(index_elements=pk_columns)
            )
            await self.session.execute(conflict)
            await self.session.flush()
        else:
            # SQLite / test doubles: SQLAlchemy's merge is a portable upsert.
            merged = self.session.merge(orm)
            if inspect.isawaitable(merged):
                await merged
            await self.session.flush()

        pk_value = (
            values[pk_columns[0]]
            if len(pk_columns) == 1
            else tuple(values[column] for column in pk_columns)
        )
        fetched = self.session.get(
            self.model_class,  # type: ignore[arg-type]
            pk_value,
            populate_existing=True,
        )
        row = await fetched if inspect.isawaitable(fetched) else fetched
        return Result.ok(self._to_domain(row or orm))  # type: ignore[arg-type]

    @staticmethod
    def _orm_to_row(orm: Any) -> dict[str, Any]:
        """Convert a transient ORM instance to a column-name to value mapping.

        Only attributes the domain-to-ORM converter actually set are included,
        so an upsert never overwrites columns owned by another flow with
        ``NULL``.
        """
        from sqlalchemy import inspect as sa_inspect

        mapper = sa_inspect(type(orm))
        attr_to_column = {attr.key: attr.columns[0].name for attr in mapper.column_attrs}
        return {
            attr_to_column[key]: value
            for key, value in vars(orm).items()
            if key in attr_to_column
        }

    async def bulk_save(
        self,
        entities: Sequence[TDomain],
        *,
        conflict_target: Sequence[str] | None = None,
        update_columns: Sequence[str] | None = None,
        preserve_columns: Sequence[str] = ("created_at",),
        batch_size: int | None = None,
        on_conflict: Literal["update", "nothing"] = "update",
    ) -> Result[BulkWriteResult]:
        """Insert or upsert many entities in chunked multi-row statements.

        This is the ingestion path for time-series data (ticks, candles,
        daily quotes): it replaces a per-entity SELECT + save loop with one
        ``INSERT ... ON CONFLICT`` per chunk.

        Parameters
        ----------
        entities:
            Domain entities to persist. An empty sequence is a no-op.
        conflict_target:
            Unique-index columns that identify a row. Defaults to the ORM
            primary key. On a TimescaleDB hypertable include the time
            partition column, e.g. ``("instrument_id", "timestamp")``.
        update_columns:
            Columns refreshed on conflict; defaults to every written column
            except the conflict target, primary key and ``preserve_columns``.
        preserve_columns:
            Columns never overwritten by the default update set. Defaults to
            ``("created_at",)`` so re-ingesting a row keeps its arrival time.
        batch_size:
            Requested rows per statement. Automatically capped below the
            driver bind-parameter limit for wide rows.
        on_conflict:
            ``"update"`` to refresh existing rows, ``"nothing"`` to skip
            duplicates (idempotent insert).

        Returns
        -------
        Result[BulkWriteResult]
            Counters for the caller ingestion report. The surrounding
            session/transaction is left open; commit is the caller's job.
        """
        if not entities:
            return Result.ok(BulkWriteResult(attempted=0, written=0, chunks=0))

        rows = [self._orm_to_row(self._to_orm(entity)) for entity in entities]
        pk_columns = [
            column.name
            for column in self.model_class.__table__.primary_key.columns  # type: ignore[attr-defined]
        ]
        target = list(conflict_target) if conflict_target is not None else pk_columns
        try:
            stats = await bulk_upsert(
                self.session,
                self.model_class,
                rows,
                conflict_target=target,
                update_columns=update_columns,
                preserve_columns=preserve_columns,
                batch_size=batch_size,
                on_conflict=on_conflict,
            )
        except (ValueError, RuntimeError, NotImplementedError) as exc:
            logger.warning("bulk_save failed for %s: %s", self.model_class.__name__, exc)
            return Result.fail(str(exc))
        return Result.ok(stats)

    async def delete(self, id: str) -> Result[bool]:
        stmt = select(self.model_class).where(self.model_class.id == id)  # type: ignore
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return Result.fail(f"{self.model_class.__name__} {id} not found")
        await self.session.delete(row)
        return Result.ok(True)

    async def list(self, page: int = 1, page_size: int = 100) -> Result[PaginatedResult[TDomain]]:
        count_stmt = select(sa_func.count()).select_from(self.model_class)
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = select(self.model_class).offset((page - 1) * page_size).limit(page_size)
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok(
            PaginatedResult(
                items=[self._to_domain(r) for r in rows],
                total=total,
                page=page,
                page_size=page_size,
                total_pages=max(1, (total + page_size - 1) // page_size),
            )
        )

    async def exists(self, id: str) -> bool:
        result = await self.get(id)
        return result.success

    def _to_domain(self, orm: TModel) -> TDomain:
        raise NotImplementedError

    def _to_orm(self, domain: TDomain) -> TModel:
        raise NotImplementedError

    @staticmethod
    def _new_id(prefix: str = "") -> str:
        return new_id(prefix)
