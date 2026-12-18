"""Paper Trading Service — simulated trading ledger driven by generated signals.

Three responsibilities:

1. **Signal journaling** — every pipeline run persists a full snapshot of each
   generated signal into ``paper_signal_snapshots`` (the daily journal the user
   asked for: all signal fields + the complete serialized payload).

2. **Trade ledger** — a simulated ``buy`` signal opens a long position in
   ``paper_trades``. Positions are closed manually (via the API) or
   automatically when a target / stop-loss / reverse signal / max-hold window
   is reached. P&L is computed on close.

3. **Accounting** — per-trade P&L plus a daily equity curve in
   ``paper_equity_history`` so the user can see how much profit/loss the
   generated signals produce over time.
"""

from __future__ import annotations

import contextlib
from datetime import datetime
from typing import Any

from core.database import AsyncSession, desc, or_, select, text
from core.ids import new_id
from core.logging import get_logger
from core.result import PaginatedResult, Result
from core.time import utc_now_naive
from models.paper_trading import (
    PaperEquityModel,
    PaperSignalSnapshotModel,
    PaperTradeModel,
)

logger = get_logger(__name__)

DEFAULT_INITIAL_CAPITAL = 1_000_000_000.0  # 1B Rial simulated account
MAX_HOLDING_DAYS = 30  # force-close open positions after this many days
_FALLBACK_STOP_PCT = 0.05   # 5% stop loss when signal parsing fails
_FALLBACK_TARGET_PCT = 0.08  # 8% target when signal parsing fails


class PaperTradingService:
    """Simulated trading service built on top of the generated signals."""

    def __init__(self, session: AsyncSession, tenant_id: str | None = None) -> None:
        self.session = session
        self.tenant_id = str(tenant_id).strip() if tenant_id and str(tenant_id).strip() else None

    def _scope_stmt(self, stmt: Any, model: Any, *, include_public: bool = False) -> Any:
        """Apply trusted tenant scope; public snapshots remain reference-visible."""
        if not self.tenant_id:
            return stmt
        tenant_filter = (
            or_(model.tenant_id == self.tenant_id, model.tenant_id.is_(None))
            if include_public
            else model.tenant_id == self.tenant_id
        )
        return stmt.where(tenant_filter)

    # ── 1. Signal journaling ──────────────────────────────────────────────

    async def snapshot_signals(
        self,
        signals: list[dict[str, Any]],
        batch_id: str | None = None,
        user_id: str | None = None,
    ) -> Result[int]:
        """Persist a full snapshot of each generated signal (journal entry).

        Args:
            signals: list of signal dicts (already enriched by the orchestrator).
            batch_id: optional batch identifier; defaults to a new id.

        Returns:
            Result with the number of persisted snapshots.
        """
        batch_id = batch_id or new_id("batch")
        inserted = 0
        existing_keys = await self._existing_snapshot_keys(signals, user_id=user_id)
        try:
            for sig in signals:
                try:
                    snap = self._signal_to_snapshot(sig, batch_id, user_id=user_id)
                except Exception:
                    logger.exception("Failed to build snapshot for signal %s", sig.get("symbol"))
                    continue
                # Dedupe: skip if the same signal (date + symbol + direction + timeframe)
                # was already journaled today — prevents duplicates when the job and a
                # manual pipeline run on the same day.
                key = (
                    snap.generated_at.strftime("%Y-%m-%d"),
                    snap.symbol,
                    snap.direction,
                    snap.timeframe,
                )
                if key in existing_keys:
                    continue
                existing_keys.add(key)
                self.session.add(snap)
                inserted += 1
            await self.session.commit()
            if inserted:
                logger.info("Paper journal: stored %d signal snapshots (batch %s)", inserted, batch_id)
            return Result.ok(inserted)
        except Exception as exc:
            await self.session.rollback()
            logger.exception("Paper journal batch failed")
            return Result.fail(str(exc))

    def _signal_to_snapshot(
        self,
        sig: dict[str, Any],
        batch_id: str,
        *,
        user_id: str | None = None,
    ) -> PaperSignalSnapshotModel:
        """Map an enriched signal dict onto the snapshot model (full journal entry)."""
        generated = sig.get("generated_at") or sig.get("timestamp") or utc_now_naive()
        if isinstance(generated, str):
            try:
                generated = datetime.fromisoformat(generated.replace("Z", "+00:00"))
            except ValueError:
                generated = utc_now_naive()
        if generated.tzinfo is not None:
            generated = generated.astimezone().replace(tzinfo=None)

        raw_price = sig.get("price") or sig.get("entry_price")
        price = float(str(raw_price)) if raw_price is not None else None

        return PaperSignalSnapshotModel(
            id=new_id("psnap"),
            batch_id=batch_id,
            generated_at=generated,
            user_id=user_id,
            tenant_id=self.tenant_id,
            symbol=str(sig.get("symbol") or ""),
            name=str(sig.get("name") or sig.get("company_name") or ""),
            market=str(sig.get("market") or "stock"),
            direction=str(sig.get("direction") or "hold"),
            timeframe=str(sig.get("timeframe") or sig.get("timeframe_filter") or "daily"),
            source=str(sig.get("source") or sig.get("signal_source") or ""),
            entry_zone=str(sig.get("entry_zone") or sig.get("entry") or ""),
            stop_loss=str(sig.get("stop_loss") or sig.get("sl") or ""),
            targets=str(sig.get("targets") or sig.get("target") or ""),
            risk_reward=str(sig.get("risk_reward") or sig.get("rr") or ""),
            position_sizing=str(sig.get("position_sizing") or sig.get("position_size") or ""),
            confirmation_condition=str(sig.get("confirmation_condition") or sig.get("confirmation") or ""),
            reason=str(sig.get("reason") or sig.get("message") or ""),
            invalidation=str(sig.get("invalidation") or ""),
            trailing_stop=str(sig.get("trailing_stop") or ""),
            price=price,
            change_pct=float(sig.get("change_pct") or 0) if sig.get("change_pct") else None,
            score=float(sig.get("score") or sig.get("total_score") or 0) if (sig.get("score") or sig.get("total_score")) else None,
            strength=float(sig.get("strength") or sig.get("signal_strength") or 0) if (sig.get("strength") or sig.get("signal_strength")) else None,
            confidence=float(sig.get("confidence") or sig.get("confidence_score") or 0) if (sig.get("confidence") or sig.get("confidence_score")) else None,
            full_signal=sig,
        )

    # ── 2. Trade ledger ────────────────────────────────────────────────────

    async def open_trade(
        self,
        snapshot_id: str,
        quantity: float = 0,
        capital_allocated: float = 0,
        entry_price: float | None = None,
        entry_notes: str | None = None,
        user_id: str | None = None,
    ) -> Result[dict[str, Any]]:
        """Open a simulated long position from a stored buy signal snapshot."""
        if self.tenant_id:
            snap = (
                await self.session.execute(
                    select(PaperSignalSnapshotModel).where(
                        PaperSignalSnapshotModel.id == snapshot_id,
                        PaperSignalSnapshotModel.tenant_id == self.tenant_id,
                    )
                )
            ).scalar_one_or_none()
        else:
            snap = await self.session.get(PaperSignalSnapshotModel, snapshot_id)
        if snap is None:
            return Result.fail(f"Snapshot {snapshot_id} not found")
        if snap.user_id is not None and snap.user_id != user_id:
            return Result.fail(f"Snapshot {snapshot_id} not found")
        if snap.direction not in ("buy", "BUY"):
            return Result.fail("Only buy signals can open a long position")

        price = entry_price or snap.price or 0
        if price <= 0:
            return Result.fail("Signal has no entry price — cannot open trade")

        # Derive target/stop prices from the signal strings when possible.
        stop = self._parse_price(snap.stop_loss)
        if stop is None or stop <= 0:
            stop = price * (1 - _FALLBACK_STOP_PCT)
            logger.warning(
                "stop_loss unparseable for %s/%s snap=%s — falling back to %.0f%% hardcoded",
                snap.symbol if hasattr(snap, "symbol") else "?",
                snap.market if hasattr(snap, "market") else "?",
                snap.id,
                _FALLBACK_STOP_PCT * 100,
            )

        target1, target2 = self._parse_targets(snap.targets, price)
        if target1 is None or target1 <= 0:
            target1 = price * (1 + _FALLBACK_TARGET_PCT)
            logger.warning(
                "target1 unparseable for snap=%s — falling back to %.0f%% hardcoded",
                snap.id,
                _FALLBACK_TARGET_PCT * 100,
            )
        if target2 is None or target2 <= 0:
            target2 = target1 * (1 + _FALLBACK_TARGET_PCT)

        if capital_allocated <= 0:
            capital_allocated = min(price * 100, DEFAULT_INITIAL_CAPITAL * 0.1)
        if quantity <= 0:
            quantity = round(capital_allocated / price, 2)

        trade = PaperTradeModel(
            id=new_id("ptrade"),
            user_id=user_id,
            tenant_id=self.tenant_id,
            signal_snapshot_id=snap.id,
            symbol=snap.symbol,
            name=snap.name,
            market=snap.market,
            timeframe=snap.timeframe,
            source=snap.source,
            confidence=snap.confidence,
            score=snap.score,
            entry_price=price,
            stop_loss_price=stop,
            target1_price=target1,
            target2_price=target2,
            quantity=quantity,
            capital_allocated=capital_allocated,
            opened_at=utc_now_naive(),
            entry_notes=entry_notes or snap.reason,
            status="open",
        )
        self.session.add(trade)
        await self.session.commit()
        logger.info("Paper trade opened: %s @ %.0f qty %.0f", trade.symbol, price, quantity)
        return Result.ok(self._trade_to_dict(trade))

    async def close_trade(
        self,
        trade_id: str,
        exit_price: float | None = None,
        exit_reason: str = "manual",
        exit_notes: str | None = None,
        user_id: str | None = None,
        _allow_legacy: bool = False,
    ) -> Result[dict[str, Any]]:
        """Close an open paper trade and compute P&L.

        With ``user_id`` set, only the owner can close the trade. Legacy
        NULL-owner rows are available only to internal maintenance or explicit
        compatibility calls.
        """
        trade = await self._get_owned_trade(trade_id, user_id, allow_legacy=_allow_legacy)
        if trade is None:
            return Result.fail(f"Trade {trade_id} not found")
        if trade.status != "open":
            return Result.fail("Trade is already closed")

        price = exit_price or await self._latest_price(trade.symbol, trade.market) or trade.entry_price
        trade.exit_price = price
        trade.status = "closed"
        trade.exit_reason = exit_reason
        trade.exit_notes = exit_notes
        trade.closed_at = utc_now_naive()

        qty = trade.quantity or 0
        trade.pnl = (price - trade.entry_price) * qty
        trade.pnl_pct = ((price - trade.entry_price) / trade.entry_price * 100) if trade.entry_price else 0.0
        holding = trade.closed_at - (trade.opened_at or trade.closed_at)
        trade.holding_days = max(1, holding.days) if holding.days >= 0 else 1

        await self.session.commit()
        logger.info(
            "Paper trade closed: %s @ %.0f → %.0f pnl %.0f (%.2f%%)",
            trade.symbol, trade.entry_price, price, trade.pnl or 0, trade.pnl_pct or 0,
        )
        await self._record_equity(user_id=user_id)
        return Result.ok(self._trade_to_dict(trade))

    async def _get_owned_trade(
        self,
        trade_id: str,
        user_id: str | None,
        *,
        allow_legacy: bool = False,
    ) -> PaperTradeModel | None:
        """Fetch a trade scoped to the authenticated owner.

        Legacy NULL-owner rows are available only to internal maintenance or
        compatibility calls that explicitly opt in. HTTP routes always pass a
        concrete user id, so an authenticated user cannot see another user's
        row or an unowned legacy row.
        """
        if self.tenant_id:
            trade = (
                await self.session.execute(
                    select(PaperTradeModel).where(
                        PaperTradeModel.id == trade_id,
                        PaperTradeModel.tenant_id == self.tenant_id,
                    )
                )
            ).scalar_one_or_none()
        else:
            trade = await self.session.get(PaperTradeModel, trade_id)
        if trade is None:
            return None
        if trade.user_id is None:
            return trade if user_id is None or allow_legacy else None
        if user_id is not None and trade.user_id == user_id:
            return trade
        return None

    async def auto_close_due_trades(self) -> Result[int]:
        """Close open trades whose target / stop / reverse-signal / max-hold fired.

        Called by a daily maintenance job. Returns the number of closed trades.
        """
        from core.database import select

        stmt = select(PaperTradeModel).where(PaperTradeModel.status == "open")
        stmt = self._scope_stmt(stmt, PaperTradeModel)
        rows = (await self.session.execute(stmt)).scalars().all()
        closed = 0
        for trade in rows:
            price = await self._latest_price(trade.symbol, trade.market)
            if not price:
                continue
            now = utc_now_naive()
            opened = trade.opened_at or now
            reason: str | None = None
            if trade.stop_loss_price and price <= trade.stop_loss_price:
                reason = "stop_loss"
            elif trade.target1_price and price >= trade.target1_price:
                reason = "target_hit"
            elif (now - opened).days >= MAX_HOLDING_DAYS:
                reason = "max_hold"
            if reason:
                await self.close_trade(
                    trade.id,
                    exit_price=price,
                    exit_reason=reason,
                    user_id=trade.user_id,
                    _allow_legacy=True,
                )
                closed += 1
        return Result.ok(closed)

    # ── 3. Accounting / dashboard ──────────────────────────────────────────

    async def get_dashboard(self, user_id: str | None = None) -> dict[str, Any]:
        """Aggregate P&L stats for the paper account (owner-scoped, see list_trades)."""
        from core.database import func

        # ``None`` retains compatibility for internal legacy maintenance only;
        # authenticated HTTP routes always pass a concrete owner and therefore
        # cannot see unowned legacy rows.
        owner_filter = PaperTradeModel.user_id == user_id if user_id else PaperTradeModel.user_id.is_(None)
        tenant_filter = self._scope_stmt(select(PaperTradeModel), PaperTradeModel).whereclause

        total_stmt = select(func.count()).select_from(PaperTradeModel).where(owner_filter)
        if tenant_filter is not None:
            total_stmt = total_stmt.where(tenant_filter)
        total_result = await self.session.execute(total_stmt)
        total = total_result.scalar() or 0

        closed_stmt = select(PaperTradeModel).where(PaperTradeModel.status == "closed", owner_filter)
        if tenant_filter is not None:
            closed_stmt = closed_stmt.where(tenant_filter)
        closed_result = await self.session.execute(closed_stmt)
        closed = closed_result.scalars().all()

        open_stmt = select(PaperTradeModel).where(PaperTradeModel.status == "open", owner_filter)
        if tenant_filter is not None:
            open_stmt = open_stmt.where(tenant_filter)
        open_result = await self.session.execute(open_stmt)
        open_trades = open_result.scalars().all()

        realized = sum(t.pnl or 0 for t in closed)
        wins = [t for t in closed if (t.pnl or 0) > 0]
        losses = [t for t in closed if (t.pnl or 0) < 0]
        win_rate = (len(wins) / len(closed) * 100) if closed else 0.0

        gross_profit = sum(t.pnl or 0 for t in wins)
        gross_loss = sum(t.pnl or 0 for t in losses)
        profit_factor = (gross_profit / abs(gross_loss)) if gross_loss else (999.0 if gross_profit else 0.0)

        avg_win = (gross_profit / len(wins)) if wins else 0.0
        avg_loss = (gross_loss / len(losses)) if losses else 0.0

        # Open position mark-to-market value using latest prices
        open_value = 0.0
        for t in open_trades:
            price = await self._latest_price(t.symbol, t.market) or t.entry_price
            open_value += (price - t.entry_price) * (t.quantity or 0)

        # Equity is always recomputed from realized + open P&L — never read back
        # from the equity table (that would freeze the curve at yesterday's value).
        equity = DEFAULT_INITIAL_CAPITAL + realized + open_value

        return {
            "initial_capital": DEFAULT_INITIAL_CAPITAL,
            "total_trades": total,
            "open_trades": len(open_trades),
            "closed_trades": len(closed),
            "realized_pnl": round(realized, 0),
            "unrealized_pnl": round(open_value, 0),
            "total_pnl": round(realized + open_value, 0),
            "win_rate": round(win_rate, 2),
            "wins": len(wins),
            "losses": len(losses),
            "gross_profit": round(gross_profit, 0),
            "gross_loss": round(gross_loss, 0),
            "profit_factor": round(profit_factor, 2),
            "avg_win": round(avg_win, 0),
            "avg_loss": round(avg_loss, 0),
            "equity": round(equity, 0),
            "updated_at": utc_now_naive().isoformat(),
        }

    async def list_trades(
        self,
        status: str | None = None,
        symbol: str | None = None,
        page: int = 1,
        page_size: int = 50,
        user_id: str | None = None,
    ) -> Result[PaginatedResult[dict[str, Any]]]:
        """List paper trades with optional filters.

        Scope: the caller's own trades. ``user_id=None`` is retained only for
        internal compatibility and selects legacy NULL-owner rows.
        """
        from core.database import func

        stmt = select(PaperTradeModel)
        count_stmt = select(func.count()).select_from(PaperTradeModel)
        owner_filter = PaperTradeModel.user_id == user_id if user_id else PaperTradeModel.user_id.is_(None)
        stmt = stmt.where(owner_filter)
        count_stmt = count_stmt.where(owner_filter)
        stmt = self._scope_stmt(stmt, PaperTradeModel)
        count_stmt = self._scope_stmt(count_stmt, PaperTradeModel)
        if status:
            stmt = stmt.where(PaperTradeModel.status == status)
            count_stmt = count_stmt.where(PaperTradeModel.status == status)
        if symbol:
            stmt = stmt.where(PaperTradeModel.symbol == symbol)
            count_stmt = count_stmt.where(PaperTradeModel.symbol == symbol)

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(desc(PaperTradeModel.opened_at)).offset((page - 1) * page_size).limit(page_size)
        rows = (await self.session.execute(stmt)).scalars().all()
        items = [self._trade_to_dict(t) for t in rows]
        return Result.ok(
            PaginatedResult(
                items=items,
                total=total,
                page=page,
                page_size=page_size,
                total_pages=max(1, (total + page_size - 1) // page_size),
            )
        )

    async def list_snapshots(
        self,
        page: int = 1,
        page_size: int = 50,
        symbol: str | None = None,
        market: str | None = None,
        direction: str | None = None,
        user_id: str | None = None,
    ) -> Result[PaginatedResult[dict[str, Any]]]:
        """List the signal journal, scoped to the authenticated owner.

        ``user_id=None`` remains an internal compatibility mode for legacy
        maintenance callers; HTTP routes always pass a concrete owner so a
        user cannot read another user's signal history.
        """
        from core.database import func

        stmt = select(PaperSignalSnapshotModel)
        count_stmt = select(func.count()).select_from(PaperSignalSnapshotModel)
        owner_filter = (
            or_(
                PaperSignalSnapshotModel.user_id == user_id,
                PaperSignalSnapshotModel.user_id.is_(None),
            )
            if user_id
            else PaperSignalSnapshotModel.user_id.is_(None)
        )
        stmt = stmt.where(owner_filter)
        count_stmt = count_stmt.where(owner_filter)
        stmt = self._scope_stmt(stmt, PaperSignalSnapshotModel, include_public=True)
        count_stmt = self._scope_stmt(count_stmt, PaperSignalSnapshotModel, include_public=True)
        if symbol:
            stmt = stmt.where(PaperSignalSnapshotModel.symbol == symbol)
            count_stmt = count_stmt.where(PaperSignalSnapshotModel.symbol == symbol)
        if market:
            stmt = stmt.where(PaperSignalSnapshotModel.market == market)
            count_stmt = count_stmt.where(PaperSignalSnapshotModel.market == market)
        if direction:
            stmt = stmt.where(PaperSignalSnapshotModel.direction == direction)
            count_stmt = count_stmt.where(PaperSignalSnapshotModel.direction == direction)

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(desc(PaperSignalSnapshotModel.generated_at)).offset((page - 1) * page_size).limit(page_size)
        rows = (await self.session.execute(stmt)).scalars().all()
        items = [self._snapshot_to_dict(s) for s in rows]
        return Result.ok(
            PaginatedResult(
                items=items,
                total=total,
                page=page,
                page_size=page_size,
                total_pages=max(1, (total + page_size - 1) // page_size),
            )
        )

    async def get_equity_history(self, limit: int = 90, user_id: str | None = None) -> list[dict[str, Any]]:
        """Return the daily equity curve (oldest → newest, last ``limit`` rows)."""
        stmt = select(PaperEquityModel)
        if user_id is not None:
            stmt = stmt.where(PaperEquityModel.user_id == user_id)
        stmt = self._scope_stmt(stmt, PaperEquityModel)
        stmt = stmt.order_by(desc(PaperEquityModel.date)).limit(limit)
        rows = list((await self.session.execute(stmt)).scalars().all())
        rows.reverse()
        return [
            {
                "date": r.date,
                "equity": r.equity,
                "cash": r.cash or 0,
                "open_value": r.open_value or 0,
                "realized_pnl": r.realized_pnl or 0,
                "open_positions": r.open_positions or 0,
                "total_closed": r.total_closed or 0,
            }
            for r in rows
        ]

    async def _record_equity(self, *, user_id: str | None = None) -> None:
        """Write today's equity row for an authenticated owner."""
        if not user_id:
            return
        try:
            dashboard = await self.get_dashboard(user_id=user_id)
            today = utc_now_naive().strftime("%Y-%m-%d")
            stmt = select(PaperEquityModel).where(
                PaperEquityModel.date == today,
                PaperEquityModel.user_id == user_id,
            )
            stmt = self._scope_stmt(stmt, PaperEquityModel)
            existing = (await self.session.execute(stmt)).scalar_one_or_none()
            if existing is None:
                existing = PaperEquityModel(
                    id=new_id("peq"),
                    user_id=user_id,
                    tenant_id=self.tenant_id,
                    date=today,
                    equity=0,
                )
            existing.equity = dashboard["equity"]
            existing.realized_pnl = dashboard["realized_pnl"]
            existing.open_value = dashboard["unrealized_pnl"]
            existing.cash = DEFAULT_INITIAL_CAPITAL + dashboard["realized_pnl"]
            existing.open_positions = dashboard["open_trades"]
            existing.total_closed = dashboard["closed_trades"]
            self.session.add(existing)
            await self.session.commit()
        except Exception:
            logger.exception("Failed to record paper equity for today")
            await self.session.rollback()

    # ── Helpers ────────────────────────────────────────────────────────────

    async def _existing_snapshot_keys(
        self,
        signals: list[dict[str, Any]],
        *,
        user_id: str | None = None,
    ) -> set[tuple[str, str, str, str]]:
        """Return the set of (date, symbol, direction, timeframe) already journaled.

        Used to dedupe snapshots so the same signal isn't stored twice when the
        daily job and a manual pipeline run on the same day.
        """
        keys: set[tuple[str, str, str, str]] = set()
        if not signals:
            return keys
        try:
            from datetime import timedelta

            recent = utc_now_naive() - timedelta(days=2)
            stmt = select(
                PaperSignalSnapshotModel.generated_at,
                PaperSignalSnapshotModel.symbol,
                PaperSignalSnapshotModel.direction,
                PaperSignalSnapshotModel.timeframe,
            ).where(
                PaperSignalSnapshotModel.generated_at >= recent,
                PaperSignalSnapshotModel.user_id == user_id,
            )
            stmt = self._scope_stmt(stmt, PaperSignalSnapshotModel, include_public=True)
            rows = (await self.session.execute(stmt)).all()
            for r in rows:
                keys.add((r[0].strftime("%Y-%m-%d"), r[1], r[2], r[3]))
        except Exception:
            logger.exception("Failed to load existing snapshot keys")
        return keys

    def _trade_to_dict(self, t: PaperTradeModel) -> dict[str, Any]:
        return {
            "id": t.id,
            "signal_snapshot_id": t.signal_snapshot_id,
            "symbol": t.symbol,
            "name": t.name or "",
            "market": t.market,
            "timeframe": t.timeframe,
            "source": t.source or "",
            "confidence": t.confidence,
            "score": t.score,
            "entry_price": t.entry_price,
            "stop_loss_price": t.stop_loss_price,
            "target1_price": t.target1_price,
            "target2_price": t.target2_price,
            "quantity": t.quantity or 0,
            "capital_allocated": t.capital_allocated or 0,
            "opened_at": t.opened_at.isoformat() if t.opened_at else None,
            "entry_notes": t.entry_notes,
            "status": t.status,
            "exit_price": t.exit_price,
            "exit_reason": t.exit_reason,
            "closed_at": t.closed_at.isoformat() if t.closed_at else None,
            "exit_notes": t.exit_notes,
            "pnl": t.pnl,
            "pnl_pct": t.pnl_pct,
            "holding_days": t.holding_days,
        }

    def _snapshot_to_dict(self, s: PaperSignalSnapshotModel) -> dict[str, Any]:
        return {
            "id": s.id,
            "batch_id": s.batch_id,
            "generated_at": s.generated_at.isoformat() if s.generated_at else None,
            "symbol": s.symbol,
            "name": s.name or "",
            "market": s.market,
            "direction": s.direction,
            "timeframe": s.timeframe,
            "source": s.source or "",
            "entry_zone": s.entry_zone,
            "stop_loss": s.stop_loss,
            "targets": s.targets,
            "risk_reward": s.risk_reward,
            "position_sizing": s.position_sizing,
            "confirmation_condition": s.confirmation_condition,
            "reason": s.reason,
            "invalidation": s.invalidation,
            "trailing_stop": s.trailing_stop,
            "price": s.price,
            "change_pct": s.change_pct,
            "score": s.score,
            "strength": s.strength,
            "confidence": s.confidence,
            "full_signal": s.full_signal,
        }

    @staticmethod
    def _parse_price(value: str | None) -> float | None:
        """Extract the first numeric value from a free-text price string."""
        if not value:
            return None
        import re

        m = re.search(r"[\d.,]+", str(value))
        if not m:
            return None
        try:
            return float(m.group(0).replace(",", ""))
        except ValueError:
            return None

    @staticmethod
    def _parse_targets(targets_str: str | None, entry_price: float) -> tuple[float | None, float | None]:
        """Parse target1 and target2 from a free-text targets string.

        Handles formats like:
            - "15000 | 17000"
            - "هدف اول: 15000 | هدف دوم: 17000"
            - "15000"
        Returns (target1, target2) where target2 is None if not found.
        """
        if not targets_str:
            return None, None
        import re

        numbers = re.findall(r"[\d.,]+", str(targets_str))
        parsed = [float(n.replace(",", "")) for n in numbers if n.replace(",", "").replace(".", "").isdigit()]

        if not parsed:
            return None, None

        target1 = parsed[0] if len(parsed) >= 1 else None
        target2 = parsed[1] if len(parsed) >= 2 else None
        return target1, target2

    async def _latest_price(self, symbol: str, market: str) -> float | None:
        """Best-effort latest close price for a symbol across known sources."""
        try:
            tables = {
                "stock": "brsapi_historical_daily",
                "gold": "brsapi_gold_currency_pro_daily_history",
                "currency": "brsapi_gold_currency_pro_daily_history",
                "commodity": "brsapi_gold_currency_pro_daily_history",
                "ime": "brsapi_ime_physical_trades",
                "crypto": "brsapi_gold_currency_pro_daily_history",
                "option": "brsapi_historical_daily",
            }
            table = tables.get(market, "brsapi_historical_daily")
            with contextlib.suppress(Exception):
                r = await self.session.execute(
                    text(
                        f"SELECT price_close FROM {table} "
                        "WHERE symbol = :sym AND price_close > 0 "
                        "ORDER BY created_at DESC NULLS LAST LIMIT 1"
                    ),
                    {"sym": symbol},
                )
                row = r.fetchone()
                if row and row[0]:
                    return float(row[0])
            # Fallback: symbol snapshot
            r = await self.session.execute(
                text(
                    "SELECT price_close FROM brsapi_symbol_snapshots "
                    "WHERE symbol = :sym AND price_close > 0 "
                    "ORDER BY fetched_at DESC LIMIT 1"
                ),
                {"sym": symbol},
            )
            row = r.fetchone()
            return float(row[0]) if row and row[0] else None
        except Exception:
            logger.debug("No latest price for %s/%s", market, symbol)
            return None
