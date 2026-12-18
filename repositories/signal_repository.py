from __future__ import annotations

from typing import Any

from sqlalchemy import and_, desc, or_, select
from sqlalchemy import func as sa_func
from sqlalchemy.ext.asyncio import AsyncSession

from core.result import PaginatedResult, Result
from domain.analytics.signal import Signal
from models.signal import SignalModel
from repositories.base_repository import InMemoryRepository
from repositories.db_base import DbRepository


class SignalRepository:
    def __init__(self, session: AsyncSession | None = None) -> None:
        self._session = session
        self._mem: InMemoryRepository[Signal] = InMemoryRepository(Signal)
        self._db: _SignalDbRepo | None = None if not session else _SignalDbRepo(session)

    async def get(
        self,
        id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[Signal]:
        if self._db:
            return await self._db.get(id, owner_id=owner_id, tenant_id=tenant_id)
        entity = self._mem._store.get(id)
        if entity is None or not _visible(entity, owner_id, tenant_id):
            return Result.fail(f"Signal {id} not found")
        return Result.ok(entity)

    async def save(self, entity: Signal) -> Result[Signal]:
        if self._db:
            return await self._db.save(entity)
        return await self._mem.save(entity)

    async def delete(
        self,
        id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[bool]:
        if self._db:
            return await self._db.delete(id, owner_id=owner_id, tenant_id=tenant_id)
        entity = self._mem._store.get(id)
        if entity is None or not _deletable(entity, owner_id, tenant_id):
            return Result.fail(f"Signal {id} not found")
        return await self._mem.delete(id)

    async def list(
        self,
        page: int = 1,
        page_size: int = 100,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[PaginatedResult[Signal]]:
        if self._db:
            return await self._db.list(page, page_size, owner_id=owner_id, tenant_id=tenant_id)
        signals = [s for s in self._mem._store.values() if _visible(s, owner_id, tenant_id)]
        total = len(signals)
        start = (page - 1) * page_size
        return Result.ok(
            PaginatedResult(
                items=sorted(signals, key=lambda s: s.created_at, reverse=True)[start : start + page_size],
                total=total,
                page=page,
                page_size=page_size,
                total_pages=max(1, (total + page_size - 1) // page_size),
            )
        )

    async def get_latest(
        self,
        instrument_id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[Signal]:
        if self._db:
            return await self._db.get_latest(instrument_id, owner_id=owner_id, tenant_id=tenant_id)
        signals = [
            s
            for s in self._mem._store.values()
            if s.instrument_id == instrument_id and _visible(s, owner_id, tenant_id)
        ]
        if not signals:
            return Result.fail(f"No signals for {instrument_id}")
        sorted_s = sorted(signals, key=lambda s: s.created_at, reverse=True)
        return Result.ok(sorted_s[0])

    async def get_by_instrument(
        self,
        instrument_id: str,
        page: int = 1,
        page_size: int = 50,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[PaginatedResult[Signal]]:
        if self._db:
            return await self._db.get_by_instrument(
                instrument_id, page, page_size, owner_id=owner_id, tenant_id=tenant_id
            )
        signals = [
            s
            for s in self._mem._store.values()
            if s.instrument_id == instrument_id and _visible(s, owner_id, tenant_id)
        ]
        total = len(signals)
        start = (page - 1) * page_size
        return Result.ok(
            PaginatedResult(
                items=sorted(signals, key=lambda s: s.created_at, reverse=True)[start : start + page_size],
                total=total,
                page=page,
                page_size=page_size,
                total_pages=max(1, (total + page_size - 1) // page_size),
            )
        )

    async def get_by_symbol(
        self,
        symbol: str,
        page: int = 1,
        page_size: int = 50,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[PaginatedResult[Signal]]:
        if self._db:
            return await self._db.get_by_symbol(
                symbol, page, page_size, owner_id=owner_id, tenant_id=tenant_id
            )
        signals = [
            s
            for s in self._mem._store.values()
            if s.symbol == symbol and _visible(s, owner_id, tenant_id)
        ]
        total = len(signals)
        start = (page - 1) * page_size
        return Result.ok(
            PaginatedResult(
                items=sorted(signals, key=lambda s: s.created_at, reverse=True)[start : start + page_size],
                total=total,
                page=page,
                page_size=page_size,
                total_pages=max(1, (total + page_size - 1) // page_size),
            )
        )


def _visible(signal: Signal, owner_id: str | None, tenant_id: str | None) -> bool:
    """Return whether a signal belongs to a caller's visibility scope.

    A missing owner scope is reserved for internal callers and retains the
    historical repository behavior. Authenticated API callers always receive
    a non-null owner id from ``get_signal_service``.
    """
    if owner_id is None:
        return True
    if signal.owner_id is None:
        return True
    if signal.owner_id != owner_id:
        return False
    return tenant_id is None or signal.tenant_id == tenant_id


def _deletable(signal: Signal, owner_id: str | None, tenant_id: str | None) -> bool:
    """Deletion is owner-only; shared reference signals are immutable here."""
    if owner_id is None:
        return True
    return signal.owner_id == owner_id and (
        tenant_id is None or signal.tenant_id == tenant_id
    )


class _SignalDbRepo(DbRepository[Signal, SignalModel]):
    model_class = SignalModel

    @staticmethod
    def _scope(owner_id: str | None, tenant_id: str | None) -> Any:
        if owner_id is None:
            return None
        public_scope = SignalModel.owner_id.is_(None)
        private_scope = SignalModel.owner_id == owner_id
        if tenant_id is not None:
            private_scope = and_(private_scope, SignalModel.tenant_id == tenant_id)
        return or_(public_scope, private_scope)

    async def get(
        self,
        id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[Signal]:
        conditions = [SignalModel.id == id]
        scope = self._scope(owner_id, tenant_id)
        if scope is not None:
            conditions.append(scope)
        result = await self.session.execute(select(SignalModel).where(*conditions))
        row = result.scalar_one_or_none()
        if row is None:
            return Result.fail(f"Signal {id} not found")
        return Result.ok(self._to_domain(row))

    async def delete(
        self,
        id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[bool]:
        conditions = [SignalModel.id == id]
        if owner_id is not None:
            conditions.append(SignalModel.owner_id == owner_id)
            if tenant_id is not None:
                conditions.append(SignalModel.tenant_id == tenant_id)
        result = await self.session.execute(select(SignalModel).where(*conditions))
        row = result.scalar_one_or_none()
        if row is None:
            return Result.fail(f"Signal {id} not found")
        await self.session.delete(row)
        return Result.ok(True)

    async def list(
        self,
        page: int = 1,
        page_size: int = 100,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[PaginatedResult[Signal]]:
        scope = self._scope(owner_id, tenant_id)
        count_stmt = select(sa_func.count()).select_from(SignalModel)
        stmt = select(SignalModel).order_by(desc(SignalModel.created_at))
        if scope is not None:
            count_stmt = count_stmt.where(scope)
            stmt = stmt.where(scope)
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0
        result = await self.session.execute(stmt.offset((page - 1) * page_size).limit(page_size))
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

    async def get_latest(
        self,
        instrument_id: str,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[Signal]:
        conditions = [SignalModel.instrument_id == instrument_id]
        scope = self._scope(owner_id, tenant_id)
        if scope is not None:
            conditions.append(scope)
        stmt = (
            select(SignalModel)
            .where(*conditions)
            .order_by(desc(SignalModel.created_at))
            .limit(1)
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return Result.fail(f"No signals for {instrument_id}")
        return Result.ok(self._to_domain(row))

    async def get_by_instrument(
        self,
        instrument_id: str,
        page: int = 1,
        page_size: int = 50,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[PaginatedResult[Signal]]:
        from sqlalchemy import func as sa_func

        conditions = [SignalModel.instrument_id == instrument_id]
        scope = self._scope(owner_id, tenant_id)
        if scope is not None:
            conditions.append(scope)

        count_stmt = (
            select(sa_func.count()).select_from(SignalModel).where(*conditions)
        )
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = (
            select(SignalModel)
            .where(*conditions)
            .order_by(desc(SignalModel.created_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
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

    async def get_by_symbol(
        self,
        symbol: str,
        page: int = 1,
        page_size: int = 50,
        *,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> Result[PaginatedResult[Signal]]:
        from sqlalchemy import func as sa_func

        conditions = [SignalModel.symbol == symbol]
        scope = self._scope(owner_id, tenant_id)
        if scope is not None:
            conditions.append(scope)

        count_stmt = select(sa_func.count()).select_from(SignalModel).where(*conditions)
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0
        stmt = (
            select(SignalModel)
            .where(*conditions)
            .order_by(desc(SignalModel.created_at))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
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

    def _to_domain(self, orm: SignalModel) -> Signal:
        from domain.common.enum_types import SignalType

        return Signal(
            id=orm.id,
            instrument_id=orm.instrument_id or "",
            signal_type=SignalType(orm.signal_type) if orm.signal_type else SignalType.NEUTRAL,
            symbol=orm.symbol or "",
            source=orm.source or "",
            strategy=orm.message or "",
            timeframe=orm.timeframe or "1d",
            description=orm.message or "",
            score=orm.strength or 0.0,
            confidence=0.0,
            created_at=orm.created_at,
            owner_id=orm.owner_id,
            tenant_id=orm.tenant_id,
        )

    def _to_orm(self, domain: Signal) -> SignalModel:
        return SignalModel(
            id=domain.id,
            instrument_id=domain.instrument_id or None,
            symbol=domain.symbol or "",
            signal_type=domain.signal_type.value if domain.signal_type else "neutral",
            strength=domain.score,
            source=domain.source or None,
            message=domain.description or None,
            timeframe=domain.timeframe or "1d",
            data_source="system",
            created_at=domain.created_at,
            owner_id=domain.owner_id,
            tenant_id=domain.tenant_id,
        )
