from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any, Literal

from sqlalchemy import Select, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.result import Result
from domain.market_data.quote import Quote
from models.quote import QuoteModel
from repositories.base_repository import InMemoryRepository
from repositories.bulk import BulkWriteResult
from repositories.db_base import DbRepository


def _validate_quote(entity: Quote) -> str | None:
    """Reject quote payloads that cannot identify or price a market row."""
    for field in ("instrument_id", "symbol", "date", "timeframe"):
        if not str(getattr(entity, field, "") or "").strip():
            return f"invalid_quote:missing_{field}"

    numeric_fields = (
        "price_close",
        "price_open",
        "price_high",
        "price_low",
        "price_last",
        "price_change",
        "price_change_pct",
        "volume",
        "value",
        "trade_count",
        "price_yesterday",
        "price_first",
        "price_max",
        "price_min",
        "ask_price",
        "ask_volume",
        "bid_price",
        "bid_volume",
    )
    for field in numeric_fields:
        value = getattr(entity, field, None)
        if value is not None:
            try:
                if float(value) < 0:
                    return f"invalid_quote:negative_{field}"
            except (TypeError, ValueError):
                return f"invalid_quote:invalid_{field}"

    high = float(entity.price_high or 0)
    low = float(entity.price_low or 0)
    if high > 0 and low > 0 and high < low:
        return "invalid_quote:ohlc_order"
    return None


class QuoteRepository:
    def __init__(self, session: AsyncSession | None = None) -> None:
        self._session = session
        self._mem: InMemoryRepository[Quote] = InMemoryRepository(Quote)
        self._db: _QuoteDbRepo | None = None if not session else _QuoteDbRepo(session)

    async def get(self, id: str) -> Result[Quote]:
        if self._db:
            return await self._db.get(id)
        return await self._mem.get(id)

    async def save(self, entity: Quote) -> Result[Quote]:
        validation_error = _validate_quote(entity)
        if validation_error:
            return Result.fail(validation_error)
        if self._db:
            return await self._db.save(entity)
        return await self._mem.save(entity)

    async def bulk_save(
        self,
        entities: Sequence[Quote],
        *,
        conflict_target: Sequence[str] | None = None,
        update_columns: Sequence[str] | None = None,
        preserve_columns: Sequence[str] = ("created_at",),
        batch_size: int | None = None,
        on_conflict: Literal["update", "nothing"] = "update",
    ) -> Result[BulkWriteResult]:
        """Insert or upsert many quotes in one chunked statement per batch.

        Quote ingestion is the highest-volume write in the platform. This
        method keeps the dual-backend contract: with a session it delegates to
        ``DbRepository.bulk_save`` (multi-row ``ON CONFLICT``), without one it
        updates the in-memory store. ``conflict_target`` defaults to the quote
        primary key; pass ``("instrument_id", "date", "timeframe")`` when the
        table has a matching unique index (including the time column on a
        TimescaleDB hypertable).
        """
        for entity in entities:
            validation_error = _validate_quote(entity)
            if validation_error:
                return Result.fail(f"{validation_error}:id={entity.id}")
        if self._db:
            return await self._db.bulk_save(
                entities,
                conflict_target=conflict_target,
                update_columns=update_columns,
                preserve_columns=preserve_columns,
                batch_size=batch_size,
                on_conflict=on_conflict,
            )
        if conflict_target:
            # Keep the in-memory backend's semantics aligned with the
            # PostgreSQL unique key used by daily ingestion.  Without this,
            # tests and local private deployments would silently accumulate a
            # second row for the same symbol/date/timeframe.
            existing_by_key = {
                tuple(getattr(entity, column, None) for column in conflict_target): entity
                for entity in self._mem._store.values()
            }
            written = 0
            for entity in entities:
                key = tuple(getattr(entity, column, None) for column in conflict_target)
                existing = existing_by_key.get(key)
                if existing is not None and on_conflict == "nothing":
                    continue
                if existing is not None and existing.id != entity.id:
                    self._mem._store.pop(existing.id, None)
                self._mem._store[entity.id] = entity
                existing_by_key[key] = entity
                written += 1
            return Result.ok(
                BulkWriteResult(
                    attempted=len(entities),
                    written=written,
                    chunks=1,
                    deduplicated=len(entities) - written,
                )
            )
        for entity in entities:
            self._mem._store[entity.id] = entity
        written = len({entity.id for entity in entities})
        return Result.ok(
            BulkWriteResult(
                attempted=written,
                written=written,
                chunks=0 if not entities else 1,
                deduplicated=len(entities) - written,
            )
        )
    async def delete(self, id: str) -> Result[bool]:
        if self._db:
            return await self._db.delete(id)
        return await self._mem.delete(id)

    async def get_all(self) -> Result[list[Quote]]:
        if self._db:
            stmt = select(QuoteModel)
            result = await self._db.session.execute(stmt)
            rows = result.scalars().all()
            return Result.ok([self._db._to_domain(r) for r in rows])
        return Result.ok(list(self._mem._store.values()))

    async def get_latest_snapshot(self, limit: int) -> Result[list[Quote]]:
        """Quotes from the newest trade date only, at most ``limit`` rows.

        Market watch needs one current snapshot per symbol, not the whole price
        history: the unbounded ``get_all()`` read it replaces built 3.4M ORM rows
        per request, which took over ten minutes to answer.
        """
        if self._db:
            return await self._db.get_latest_snapshot(limit)
        store = self._mem._store.values()
        if not store:
            return Result.ok([])
        latest = max(q.date or "" for q in store)
        rows = sorted(
            (q for q in store if (q.date or "") == latest),
            key=lambda q: q.symbol or "",
        )
        return Result.ok(rows[:limit])

    async def get_latest(self, instrument_id: str) -> Result[Quote]:
        if self._db:
            return await self._db.get_latest(instrument_id)
        quotes = [q for q in self._mem._store.values() if q.instrument_id == instrument_id]
        if not quotes:
            return Result.fail(f"No quotes for {instrument_id}")
        sorted_q = sorted(quotes, key=lambda q: (q.date, q.time), reverse=True)
        return Result.ok(sorted_q[0])

    async def get_range(
        self, instrument_id: str, start_date: date, end_date: date, timeframe: str = "1d"
    ) -> Result[list[Quote]]:
        if self._db:
            return await self._db.get_range(instrument_id, start_date, end_date, timeframe)
        quotes = [
            q
            for q in self._mem._store.values()
            if q.instrument_id == instrument_id and q.date >= start_date.isoformat() and q.date <= end_date.isoformat()
        ]
        return Result.ok(sorted(quotes, key=lambda q: (q.date, q.time)))

    async def get_by_instrument(self, instrument_id: str) -> Result[list[Quote]]:
        """Get all quotes for a given instrument (used for upsert matching)."""
        if self._db:
            return await self._db.get_by_instrument(instrument_id)
        quotes = [q for q in self._mem._store.values() if q.instrument_id == instrument_id]
        return Result.ok(quotes)

    async def get_range_by_symbol(
        self, symbol: str, start_date: date, end_date: date
    ) -> Result[list[Quote]]:
        """Quote history for a symbol string (not instrument_id)."""
        if self._db:
            return await self._db.get_range_by_symbol(symbol, start_date, end_date)
        quotes = [
            q
            for q in self._mem._store.values()
            if (q.symbol or "") == symbol
            and q.date >= start_date.isoformat()
            and q.date <= end_date.isoformat()
        ]
        return Result.ok(sorted(quotes, key=lambda q: (q.date, q.time)))

    async def get_by_date(self, instrument_id: str, date_str: str) -> Result[Quote | None]:
        """Find a single quote by instrument + exact date."""
        if self._db:
            return await self._db.get_by_date(instrument_id, date_str)
        for q in self._mem._store.values():
            if q.instrument_id == instrument_id and q.date == date_str:
                return Result.ok(q)
        return Result.ok(None)

    async def get_date_id_map(
        self, instrument_id: str, date_strings: Sequence[str]
    ) -> Result[dict[str, str]]:
        """Map each requested date to the newest existing quote id.

        Used by the CSV importer to decide insert-vs-update with one query
        instead of one ``get_by_date`` per row, then feed the whole file to
        ``bulk_save``. Duplicate rows for a date deliberately resolve to the
        last-ingested row. Dates without a quote are absent from the map.
        """
        if self._db:
            return await self._db.get_date_id_map(instrument_id, date_strings)
        wanted = set(date_strings)
        newest: dict[str, Quote] = {}
        for quote in self._mem._store.values():
            if quote.instrument_id != instrument_id or quote.date not in wanted:
                continue
            current = newest.get(quote.date)
            rank = (str(quote.created_at or ""), quote.id)
            if current is None or rank > (str(current.created_at or ""), current.id):
                newest[quote.date] = quote
        return Result.ok({date_value: quote.id for date_value, quote in newest.items()})

    async def get_market_summary(self) -> Result[dict[str, Any]]:
        if self._db:
            return await self._db.get_market_summary()
        return Result.ok(
            {
                "total_instruments": len({q.instrument_id for q in self._mem._store.values()}),
                "total_quotes": len(self._mem._store),
            }
        )

    async def get_top_gainers(self, limit: int = 10) -> Result[list[Quote]]:
        if self._db:
            return await self._db.get_top_gainers(limit)
        rows = sorted(self._latest_rows(), key=lambda q: q.price_change_pct or 0.0, reverse=True)
        return Result.ok(rows[:limit])

    async def get_top_losers(self, limit: int = 10) -> Result[list[Quote]]:
        if self._db:
            return await self._db.get_top_losers(limit)
        rows = sorted(self._latest_rows(), key=lambda q: q.price_change_pct or 0.0)
        return Result.ok(rows[:limit])

    async def get_most_active(self, limit: int = 10) -> Result[list[Quote]]:
        if self._db:
            return await self._db.get_most_active(limit)
        rows = sorted(self._latest_rows(), key=lambda q: q.value or 0.0, reverse=True)
        return Result.ok(rows[:limit])

    def _latest_rows(self) -> list[Quote]:
        """One current quote per symbol on the newest trade date (audit API-01).

        The in-memory store mirrors the SQL rules: keep only the newest
        ``date``, then collapse each symbol to its most recently inserted row.
        """
        store = list(self._mem._store.values()) if self._mem else []
        if not store:
            return []
        latest = max((q.date or "") for q in store)
        best: dict[str, Quote] = {}
        for q in store:
            if (q.date or "") != latest:
                continue
            key = q.symbol or q.instrument_id
            current = best.get(key)
            signature = (str(getattr(q, "created_at", "") or ""), q.id)
            if current is None or signature > (str(getattr(current, "created_at", "") or ""), current.id):
                best[key] = q
        return list(best.values())

    async def list(self, page: int = 1, page_size: int = 100) -> Result[Any]:
        if self._db:
            return await self._db.list(page, page_size)
        return await self._mem.list(page, page_size)


class _QuoteDbRepo(DbRepository[Quote, QuoteModel]):
    model_class = QuoteModel

    async def get_latest_snapshot(self, limit: int) -> Result[list[Quote]]:
        """Bounded read of the newest trade date's quotes.

        ``quotes.date`` is a VARCHAR holding ISO Gregorian dates for the recent
        rows (older rows carry Jalali dates), so ``MAX(date)`` picks the newest
        stored trade date.  The equality filter lets the ``ix_quotes_date`` index
        do the work and caps the result at ``limit`` rows instead of streaming
        the full 3.4M-row table into Python objects.
        """
        latest_date = select(func.max(QuoteModel.date)).scalar_subquery()
        stmt = (
            select(QuoteModel)
            .where(QuoteModel.date == latest_date)
            .order_by(QuoteModel.symbol)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    async def get_latest(self, instrument_id: str) -> Result[Quote]:
        stmt = (
            select(QuoteModel)
            .where(QuoteModel.instrument_id == instrument_id)
            .order_by(desc(QuoteModel.date), desc(QuoteModel.time))
            .limit(1)
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return Result.fail(f"No quotes for {instrument_id}")
        return Result.ok(self._to_domain(row))

    async def get_range(
        self, instrument_id: str, start_date: date, end_date: date, timeframe: str = "1d"
    ) -> Result[list[Quote]]:
        stmt = (
            select(QuoteModel)
            .where(
                QuoteModel.instrument_id == instrument_id,
                QuoteModel.date >= start_date.isoformat(),
                QuoteModel.date <= end_date.isoformat(),
            )
            .order_by(QuoteModel.date, QuoteModel.time)
        )
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    async def get_range_by_symbol(
        self, symbol: str, start_date: date, end_date: date
    ) -> Result[list[Quote]]:
        stmt = (
            select(QuoteModel)
            .where(
                QuoteModel.symbol == symbol,
                QuoteModel.date >= start_date.isoformat(),
                QuoteModel.date <= end_date.isoformat(),
            )
            .order_by(QuoteModel.date, QuoteModel.time)
        )
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    async def get_by_instrument(self, instrument_id: str) -> Result[list[Quote]]:
        stmt = select(QuoteModel).where(QuoteModel.instrument_id == instrument_id)
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    async def get_by_date(self, instrument_id: str, date_str: str) -> Result[Quote | None]:
        stmt = (
            select(QuoteModel)
            .where(QuoteModel.instrument_id == instrument_id, QuoteModel.date == date_str)
            .limit(1)
        )
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return Result.ok(None)
        return Result.ok(self._to_domain(row))

    async def get_date_id_map(
        self, instrument_id: str, date_strings: Sequence[str]
    ) -> Result[dict[str, str]]:
        """One query (per 1 000 dates) for the ids of existing daily quotes."""
        wanted = [value for value in dict.fromkeys(date_strings) if value]
        if not wanted:
            return Result.ok({})

        mapping: dict[str, str] = {}
        # 900 stays below the legacy SQLite ceiling of 999 bind variables;
        # PostgreSQL handles the same chunk trivially.
        for start in range(0, len(wanted), 900):
            chunk = wanted[start : start + 900]
            stmt = (
                select(QuoteModel.date, QuoteModel.id)
                .where(
                    QuoteModel.instrument_id == instrument_id,
                    QuoteModel.date.in_(chunk),
                )
                .order_by(desc(QuoteModel.created_at), desc(QuoteModel.id))
            )
            rows = (await self.session.execute(stmt)).all()
            for date_value, quote_id in rows:
                if date_value is not None:
                    mapping.setdefault(date_value, quote_id)
        return Result.ok(mapping)

    async def get_market_summary(self) -> Result[dict[str, Any]]:
        from sqlalchemy import func as sa_func
        from sqlalchemy import select

        total_inst_stmt = select(sa_func.count(QuoteModel.instrument_id.distinct())).select_from(QuoteModel)
        total_inst = await self.session.execute(total_inst_stmt)
        total_q_stmt = select(sa_func.count()).select_from(QuoteModel)
        total_q = await self.session.execute(total_q_stmt)
        return Result.ok(
            {
                "total_instruments": total_inst.scalar() or 0,
                "total_quotes": total_q.scalar() or 0,
            }
        )

    def _latest_ranked_quotes(self) -> Any:
        """Row-numbered ids of the current quote per symbol on the newest date.

        ``quotes.date`` is a VARCHAR of ISO Gregorian dates for recent rows, so
        ``MAX(date)`` is the newest stored session. ``quotes.time`` is stored in
        mixed formats (``"091345"`` and ``"09:13:45"`` both occur in fixtures),
        so it cannot order snapshots; ``created_at`` (ingestion time) followed by
        ``id`` is used instead so exactly one row per symbol survives.
        """
        latest_date = select(func.max(QuoteModel.date)).scalar_subquery()
        return (
            select(
                QuoteModel.id.label("id"),
                func.row_number()
                .over(
                    partition_by=func.coalesce(QuoteModel.symbol, QuoteModel.instrument_id),
                    order_by=(QuoteModel.created_at.desc(), QuoteModel.id.desc()),
                )
                .label("rank"),
            )
            .where(QuoteModel.date == latest_date)
            .subquery()
        )

    def _top_stmt(self, order_by: Any, limit: int) -> Select[Any]:
        ranked = self._latest_ranked_quotes()
        return (
            select(QuoteModel)
            .join(ranked, QuoteModel.id == ranked.c.id)
            .where(ranked.c.rank == 1)
            .order_by(order_by)
            .limit(limit)
        )

    async def get_top_gainers(self, limit: int = 10) -> Result[list[Quote]]:
        """Best movers of the newest trade date, one row per symbol (API-01)."""
        stmt = self._top_stmt(QuoteModel.price_change_pct.desc().nullslast(), limit)
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    async def get_top_losers(self, limit: int = 10) -> Result[list[Quote]]:
        """Worst movers of the newest trade date, one row per symbol (API-01)."""
        stmt = self._top_stmt(QuoteModel.price_change_pct.asc().nullslast(), limit)
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    async def get_most_active(self, limit: int = 10) -> Result[list[Quote]]:
        """Most traded of the newest trade date, one row per symbol (API-01)."""
        stmt = self._top_stmt(QuoteModel.value.desc().nullslast(), limit)
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return Result.ok([self._to_domain(r) for r in rows])

    def _to_domain(self, orm: QuoteModel) -> Quote:
        return Quote(
            id=orm.id,
            instrument_id=orm.instrument_id,
            symbol=orm.symbol or "",
            price_close=orm.price_close or 0.0,
            price_open=orm.price_open or 0.0,
            price_high=orm.price_high or 0.0,
            price_low=orm.price_low or 0.0,
            price_last=orm.price_last or 0.0,
            price_change=orm.price_change or 0.0,
            price_change_pct=orm.price_change_pct or 0.0,
            volume=orm.volume or 0,
            value=orm.value or 0.0,
            trade_count=orm.trade_count or 0,
            price_yesterday=orm.price_yesterday or 0.0,
            price_first=orm.price_first or 0.0,
            price_max=orm.price_max or 0.0,
            price_min=orm.price_min or 0.0,
            ask_price=orm.ask_price or 0.0,
            ask_volume=orm.ask_volume or 0,
            bid_price=orm.bid_price or 0.0,
            bid_volume=orm.bid_volume or 0,
            time=orm.time or "",
            date=orm.date or "",
            gregorian_date=orm.gregorian_date,
            shamsi_date=orm.shamsi_date or "",
            timeframe=orm.timeframe or "1d",
            data_source=orm.data_source or "tsetmc",
            created_at=orm.created_at,
        )

    def _to_orm(self, domain: Quote) -> QuoteModel:
        return QuoteModel(
            id=domain.id,
            instrument_id=domain.instrument_id,
            symbol=domain.symbol or None,
            price_close=domain.price_close or None,
            price_open=domain.price_open or None,
            price_high=domain.price_high or None,
            price_low=domain.price_low or None,
            price_last=domain.price_last or None,
            price_change=domain.price_change or None,
            price_change_pct=domain.price_change_pct or None,
            volume=domain.volume or None,
            value=domain.value or None,
            trade_count=domain.trade_count or None,
            price_yesterday=domain.price_yesterday or None,
            price_first=domain.price_first or None,
            price_max=domain.price_max or None,
            price_min=domain.price_min or None,
            ask_price=domain.ask_price or None,
            ask_volume=domain.ask_volume or None,
            bid_price=domain.bid_price or None,
            bid_volume=domain.bid_volume or None,
            time=domain.time or None,
            date=domain.date or None,
            gregorian_date=domain.gregorian_date,
            shamsi_date=domain.shamsi_date or None,
            timeframe=domain.timeframe or "1d",
            data_source=domain.data_source or "tsetmc",
            created_at=domain.created_at,
        )
