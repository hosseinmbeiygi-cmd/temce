"""Rate collectors. Fixture (default) or live Tgju/Nobitex via CURRENCY_USE_LIVE."""

from __future__ import annotations

import dataclasses

from apps.currency_service.domain.entities import RateSnapshot
from apps.currency_service.infra.fixtures import load_fixture_snapshot

# Every field of a fixture snapshot is a baseline number, never an observation.
_ALL_VENUES = ("free", "usdt", "nima", "official_cbi")


class FixtureCollector:
    """Returns a fresh ``RateSnapshot`` per call.

    No network. No DB. Stateless — pure in-memory mock. Because nothing here was
    observed from a market venue, the snapshot is fully tagged as degraded and
    ``is_live=False`` so it can never be mistaken for a real rate.
    """

    async def fetch(self) -> RateSnapshot:
        snap = load_fixture_snapshot()
        return dataclasses.replace(
            snap,
            free=dataclasses.replace(snap.free, is_live=False),
            usdt=dataclasses.replace(snap.usdt, is_live=False),
            nima=dataclasses.replace(snap.nima, is_live=False),
            degraded_venues=_ALL_VENUES,
        )


def get_collector():
    """FixtureCollector unless CURRENCY_USE_LIVE=true → LiveCollector."""
    from apps.currency_service.config import settings

    if settings.use_live:
        from apps.currency_service.infra.collectors import LiveCollector

        return LiveCollector()
    return FixtureCollector()
