from __future__ import annotations

import builtins
from typing import Any, cast

from core.database import AsyncSession
from core.ids import new_id
from core.logging import get_logger
from core.result import PaginatedResult, Result
from domain.analytics.signal import Signal
from domain.common.enum_types import SignalType
from repositories.signal_repository import SignalRepository

logger = get_logger(__name__)


class SignalService:
    def __init__(
        self,
        signal_repo: SignalRepository | None = None,
        session: AsyncSession | None = None,
        owner_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        if signal_repo is None:
            signal_repo = SignalRepository(session=session)
        self.signal_repo = signal_repo
        self._session = session
        self.owner_id = owner_id
        self.tenant_id = tenant_id

    async def create(
        self, instrument_id: str, signal_type: SignalType, score: float = 0.0, confidence: float = 0.0, **kwargs: Any
    ) -> Result[Signal]:
        # Ownership is server-derived. Ignore any similarly named body fields
        # so a client cannot create a signal in another user's scope.
        kwargs.pop("owner_id", None)
        kwargs.pop("tenant_id", None)
        normalized_type = signal_type if isinstance(signal_type, SignalType) else SignalType(signal_type)
        raw_extra = kwargs.pop("extra", None)
        extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}
        # The legacy persistence endpoint has no auditable bar-close timestamp,
        # execution state, or decision-engine release contract. Keep the record
        # for manual/history use, but never let client-supplied flags turn it
        # into an actionable directional signal.
        if normalized_type in {
            SignalType.BULLISH,
            SignalType.BEARISH,
            SignalType.STRONG_BUY,
            SignalType.STRONG_SELL,
        }:
            extra["is_actionable"] = False
            extra["lifecycle_status"] = "manual_unconfirmed"
            extra["decision_verdict"] = "not_released"
        signal = Signal(
            id=new_id("sig"),
            instrument_id=instrument_id,
            signal_type=normalized_type,
            score=score,
            confidence=confidence,
            owner_id=self.owner_id,
            tenant_id=self.tenant_id,
            extra=extra,
            **kwargs,
        )
        return await self.signal_repo.save(signal)

    async def generate(self, symbol: str, **kwargs: Any) -> Result[dict[str, Any]]:
        from services.multi_market_signal_engine import MultiMarketSignalEngine

        try:
            engine = MultiMarketSignalEngine(session=self._session)
            signals, reports = await engine.generate_all(
                market_filter=kwargs.get("market", "all"),
                timeframe_filter=kwargs.get("timeframe", "all"),
                signal_filter=kwargs.get("direction", "all"),
                limit=10,
            )

            symbol_signals = [s for s in signals if s.symbol == symbol]
            if symbol_signals:
                s = symbol_signals[0]
                payload: dict[str, Any] = {
                    "id": new_id("sig"),
                    "symbol": s.symbol,
                    "direction": s.direction,
                    "score": s.score,
                    "strength": s.strength,
                    "confidence": s.confidence,
                    "reason": s.reason,
                    "market": s.market,
                    "price": s.price,
                    "change_pct": s.change_pct,
                    "success": True,
                    # Legacy producers may not expose the lifecycle fields;
                    # normalize those values to fail-closed defaults instead
                    # of dropping the contract from this response.
                    "bar_confirmed": getattr(s, "bar_confirmed", False)
                    if isinstance(getattr(s, "bar_confirmed", False), bool) else False,
                    "bar_close_at": getattr(s, "bar_close_at", None)
                    if isinstance(getattr(s, "bar_close_at", None), str) else None,
                    "execution_status": getattr(s, "execution_status", None)
                    if isinstance(getattr(s, "execution_status", None), str) else None,
                    "decision_verdict": getattr(s, "decision_verdict", None)
                    if isinstance(getattr(s, "decision_verdict", None), str) else None,
                }
                from services.signal_lifecycle import public_signal_payload

                return Result.ok(public_signal_payload(payload))

            return Result.ok({
                "id": new_id("sig"),
                "symbol": symbol,
                "direction": "hold",
                "score": 50.0,
                "strength": 0.0,
                "confidence": 0.0,
                "reason": "سیگنالی شناسایی نشد",
                "success": True,
            })
        except Exception as e:
            logger.warning("Signal generation failed for %s: %s", symbol, e)
            return Result.ok({
                "id": new_id("sig"),
                "symbol": symbol,
                "direction": "hold",
                "score": 0.0,
                "confidence": 0.0,
                "reason": f"خطا در تولید سیگنال: {e}",
                "success": False,
            })

    async def get_latest(self, instrument_id: str) -> Result[Signal | None]:
        result = await self.signal_repo.get_latest(
            instrument_id, owner_id=self.owner_id, tenant_id=self.tenant_id
        )
        return cast(Result[Signal | None], result)

    async def get_latest_by_identifier(self, identifier: str) -> Result[Signal | None]:
        """Resolve a legacy route identifier as instrument id, then as ``l18``.

        The public symbol page passes the BrsApi/TSETMC symbol, while the
        legacy service method was named for the internal instrument id.  Keep
        the old contract first and fall back only when it has no visible row;
        both lookups remain owner/tenant scoped.
        """
        result = await self.get_latest(identifier)
        if not result.success or result.value is not None:
            return result
        by_symbol = await self.signal_repo.get_by_symbol(
            identifier, 1, 1, owner_id=self.owner_id, tenant_id=self.tenant_id
        )
        if by_symbol.success:
            page_result = by_symbol.unwrap()
            if page_result.items:
                return Result.ok(page_result.items[0])
        return Result.ok(None)

    async def list(
        self, instrument_id: str | None = None, page: int = 1, page_size: int = 50
    ) -> Result[PaginatedResult[dict[str, Any]]]:
        if instrument_id:
            result = await self.signal_repo.get_by_instrument(
                instrument_id,
                page,
                page_size,
                owner_id=self.owner_id,
                tenant_id=self.tenant_id,
            )
        else:
            result = await self.signal_repo.list(
                page,
                page_size,
                owner_id=self.owner_id,
                tenant_id=self.tenant_id,
            )

        if not result.success:
            return Result.fail(result.error or "signal query failed")

        page_result = result.unwrap()
        items: builtins.list[dict[str, Any]] = [vars(sig) for sig in page_result.items]
        items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        return Result.ok(
            PaginatedResult(
                items=items,
                total=page_result.total,
                page=page_result.page,
                page_size=page_result.page_size,
                total_pages=page_result.total_pages,
            )
        )

    async def list_by_identifier(
        self, identifier: str, page: int = 1, page_size: int = 50
    ) -> Result[PaginatedResult[dict[str, Any]]]:
        """List signals by internal instrument id or BrsApi/TSETMC symbol.

        Existing callers may use either identifier.  The internal-id lookup
        remains authoritative when it has rows; symbol fallback is used only
        for an empty result and is always scoped to the authenticated owner and
        tenant.
        """
        result = await self.list(instrument_id=identifier, page=page, page_size=page_size)
        if not result.success:
            return result
        page_result = result.unwrap()
        if page_result.total > 0:
            return result
        by_symbol = await self.signal_repo.get_by_symbol(
            identifier,
            page,
            page_size,
            owner_id=self.owner_id,
            tenant_id=self.tenant_id,
        )
        if not by_symbol.success:
            return Result.ok(
                PaginatedResult(items=[], total=0, page=page, page_size=page_size, total_pages=1)
            )
        symbol_page_result = by_symbol.unwrap()
        items = [vars(sig) for sig in symbol_page_result.items]
        items.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return Result.ok(
            PaginatedResult(
                items=items,
                total=symbol_page_result.total,
                page=symbol_page_result.page,
                page_size=symbol_page_result.page_size,
                total_pages=symbol_page_result.total_pages,
            )
        )

    async def list_signals(self, page: int = 1, page_size: int = 50) -> Result[PaginatedResult[dict[str, Any]]]:
        return await self.list(page=page, page_size=page_size)

    async def get_by_symbol(self, symbol: str) -> Result[builtins.list[Signal]]:
        result = await self.signal_repo.get_by_symbol(
            symbol, 1, 100, owner_id=self.owner_id, tenant_id=self.tenant_id
        )
        if result.success and result.value:
            return Result.ok(result.value.items)
        return Result.ok([])

    async def get(self, signal_id: str) -> Result[Signal | None]:
        res = await self.signal_repo.get(
            signal_id, owner_id=self.owner_id, tenant_id=self.tenant_id
        )
        if not res.success:
            return Result.fail(res.error or f"signal {signal_id} not found")
        return Result.ok(res.value)

    async def get_signal(self, signal_id: str) -> Result[dict[str, Any] | None]:
        result = await self.signal_repo.get(
            signal_id, owner_id=self.owner_id, tenant_id=self.tenant_id
        )
        if result.success and result.value:
            return Result.ok(vars(result.value))
        return Result.ok(None)

    async def bulk_generate(
        self, symbols: builtins.list[str], strategy: str = "technical"
    ) -> Result[builtins.list[Any]]:
        from services.multi_market_signal_engine import MultiMarketSignalEngine

        try:
            engine = MultiMarketSignalEngine(session=self._session)
            signals, _ = await engine.generate_all(limit=len(symbols))
            return Result.ok(signals)
        except Exception as e:
            logger.warning("Bulk signal generation failed: %s", e)
            return Result.ok([])
