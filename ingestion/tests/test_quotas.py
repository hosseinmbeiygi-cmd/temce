"""Tests for the ingestion quota/budget layer (no network, no Redis)."""

from __future__ import annotations

import pytest

from ingestion.quotas import (
    INGESTION_QUOTA_PROFILE,
    IngestionQuotaTracker,
    QuotaExceededError,
    QuotaProfile,
    QuotaSnapshot,
    assess_active_profile,
    build_ingestion_governor,
)


class FakeGovernor:
    def __init__(self, stats: dict) -> None:
        self._stats = stats
        self.block_locations: list[str] = []

    async def stats(self) -> dict:
        return self._stats

    async def report_302(self, location: str = "") -> None:
        self.block_locations.append(location)


def _stats(*, used: int = 100, blocked: bool = False) -> dict:
    return {
        "governor": {"backend": "redis", "initialized": True},
        "global": {
            "daily_count": used,
            "daily_limit": 5_000,
            "daily_remaining": max(0, 5_000 - used),
            "5min_count": 5,
            "5min_limit": 300,
        },
        "block": {"blocked": blocked, "blocked_until": "2026-09-12T14:00:00+03:30"},
    }


def test_profile_rejects_invalid_limits() -> None:
    with pytest.raises(ValueError):
        QuotaProfile(daily_limit=0, five_min_limit=10)
    with pytest.raises(ValueError):
        QuotaProfile(daily_limit=100, five_min_limit=0)
    with pytest.raises(ValueError):
        QuotaProfile(daily_limit=100, five_min_limit=200)


def test_ingestion_profile_matches_requested_plan() -> None:
    assert INGESTION_QUOTA_PROFILE.five_min_limit == 1000
    assert INGESTION_QUOTA_PROFILE.daily_limit == 5_000


def test_snapshot_math_from_governor_stats() -> None:
    snapshot = QuotaSnapshot.from_governor_stats(_stats(used=4_990), INGESTION_QUOTA_PROFILE)
    assert snapshot.daily_remaining == 10
    assert snapshot.five_min_remaining == 295
    assert snapshot.daily_used_pct == 99.8
    assert snapshot.exhausted is False
    assert snapshot.backend == "redis"


def test_snapshot_marks_exhausted() -> None:
    snapshot = QuotaSnapshot.from_governor_stats(_stats(used=5_000), INGESTION_QUOTA_PROFILE)
    assert snapshot.exhausted is True
    assert snapshot.daily_remaining == 0


async def test_tracker_has_headroom_and_ensure() -> None:
    tracker = IngestionQuotaTracker(FakeGovernor(_stats()), profile=INGESTION_QUOTA_PROFILE)
    assert await tracker.has_headroom() is True
    snapshot = await tracker.ensure_headroom()
    assert snapshot.daily_used == 100


async def test_tracker_rejects_when_exhausted() -> None:
    tracker = IngestionQuotaTracker(
        FakeGovernor(_stats(used=5_000)),
        profile=INGESTION_QUOTA_PROFILE,
    )
    assert await tracker.has_headroom() is False
    with pytest.raises(QuotaExceededError):
        await tracker.ensure_headroom()


async def test_tracker_rejects_when_blocked() -> None:
    tracker = IngestionQuotaTracker(
        FakeGovernor(_stats(blocked=True)),
        profile=INGESTION_QUOTA_PROFILE,
    )
    with pytest.raises(QuotaExceededError, match="cooldown"):
        await tracker.ensure_headroom()


async def test_tracker_forwards_block_signal() -> None:
    governor = FakeGovernor(_stats())
    tracker = IngestionQuotaTracker(governor, profile=INGESTION_QUOTA_PROFILE)
    await tracker.record_block("http://heavy/file.zip")
    assert governor.block_locations == ["http://heavy/file.zip"]


def test_default_assessment_matches_shared_settings() -> None:
    assessment = assess_active_profile(INGESTION_QUOTA_PROFILE)
    assert assessment.recommended_env == {}
    assert assessment.matched is True
    assert assessment.drift == ()


async def test_default_follows_lower_active_caps_without_recommending_a_raise(monkeypatch) -> None:
    from brsapi.config import settings

    monkeypatch.setattr(settings, "global_daily_limit", 1200)
    monkeypatch.setattr(settings, "global_5min_limit", 50)
    assessment = assess_active_profile()
    assert assessment.matched is True
    assert assessment.recommended_env == {}
    governor = build_ingestion_governor(persist=False)
    assert await governor.available_daily() == 1200
    assert (await governor.stats())["global"]["5min_limit"] == 50


async def test_explicit_custom_profile_remains_tighter(monkeypatch) -> None:
    from brsapi.config import settings

    monkeypatch.setattr(settings, "global_daily_limit", 5000)
    monkeypatch.setattr(settings, "global_5min_limit", 300)
    profile = QuotaProfile(daily_limit=2000, five_min_limit=150, label="custom")
    governor = build_ingestion_governor(profile, persist=False)
    assert await governor.available_daily() == 2000
    assert (await governor.stats())["global"]["5min_limit"] == 150
    assert assess_active_profile(profile).matched is True


async def test_custom_profile_cannot_exceed_absolute_ceiling() -> None:
    profile = QuotaProfile(daily_limit=20_000, five_min_limit=9000)
    governor = build_ingestion_governor(profile, persist=False)
    assert await governor.available_daily() <= 5000
    assert (await governor.stats())["global"]["5min_limit"] <= 1000
    assert assess_active_profile(profile).recommended_env == {}
