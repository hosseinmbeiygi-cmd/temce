"""Read-only serving facade for adapter-backed opportunity ranking."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from temce.ranking import Market, QuarantinedSymbol, RankingResult, rank_opportunities
from temce.ranking.adapters import (
    SqlAlchemyRankingSnapshotReader,
    build_ranking_inputs_from_snapshot,
)


class RankingService:
    """Load one repository snapshot, fail closed, rank, and apply per-market limits."""

    def __init__(self, snapshot_reader: Any) -> None:
        self._snapshot_reader = snapshot_reader

    async def get_top_opportunities(
        self,
        market: Market | None = None,
        limit: int = 20,
        *,
        now: datetime | None = None,
    ) -> RankingResult:
        """Return up to ``limit`` ranked rows per market (or for one market).

        When ``market`` is omitted the limit is applied independently to each
        market group, matching the engine's market-specific rank numbering.
        The supplied reader is expected to use a read-only/replica session.
        """
        if limit < 1 or limit > 100:
            raise ValueError("limit must be between 1 and 100")
        point_in_time = now or datetime.now(UTC)
        source_snapshot = await self._snapshot_reader.load_snapshot(now=point_in_time)
        batch = build_ranking_inputs_from_snapshot(
            source_snapshot,
            now=point_in_time,
            gold_underlying_instrument_ids=getattr(self._snapshot_reader, "gold_underlying_instrument_ids", None),
        )
        ranked = rank_opportunities(
            batch.candidates,
            now=point_in_time,
            policy=batch.eligibility_policy,
        )
        if market is not None:
            ranked_rows = [row for row in ranked.ranked_opportunities if row.market == market][:limit]
        else:
            # Retain the first N from each independently ranked market group.
            ranked_rows = [
                row
                for group in Market
                for row in [item for item in ranked.ranked_opportunities if item.market == group][:limit]
            ]
        quarantine_by_key: dict[tuple[Market | None, str, str], QuarantinedSymbol] = {}
        for row in [*batch.quarantined_symbols, *ranked.quarantined_symbols]:
            key = (row.market, row.symbol, row.instrument_id)
            previous = quarantine_by_key.get(key)
            if previous is None:
                quarantine_by_key[key] = row
            else:
                reasons = sorted(set(previous.reason_codes) | set(row.reason_codes), key=lambda item: item.value)
                quarantine_by_key[key] = previous.model_copy(update={"reason_codes": reasons})
        quarantined = sorted(
            quarantine_by_key.values(),
            key=lambda row: (str(row.market or ""), row.symbol, row.instrument_id),
        )
        return RankingResult(ranked_opportunities=ranked_rows, quarantined_symbols=quarantined)


async def get_top_opportunities(
    session: AsyncSession,
    market: Market | None = None,
    limit: int = 20,
    *,
    now: datetime | None = None,
    gold_underlying_instrument_ids: Mapping[str, str] | None = None,
    candidate_limit: int = 2000,
) -> RankingResult:
    """Convenience service entrypoint; executes SELECTs only on the given session."""
    reader = SqlAlchemyRankingSnapshotReader(
        session,
        candidate_limit=candidate_limit,
        gold_underlying_instrument_ids=gold_underlying_instrument_ids,
    )
    return await RankingService(reader).get_top_opportunities(market=market, limit=limit, now=now)
