from __future__ import annotations

from datetime import UTC, datetime

import pytest

from services.data_gap_store import (
    GapTransitionError,
    mark_gap_healed,
    mark_gap_healing,
    record_open_gap,
    transition_gap_status,
)
from services.data_layer import DataGapModel, fetch_with_fallback


class _Session:
    def __init__(self) -> None:
        self.added = []
        self.flushed = 0

    def add(self, value) -> None:
        self.added.append(value)

    async def flush(self) -> None:
        self.flushed += 1


class _SyncSession:
    def __init__(self) -> None:
        self.added = []
        self.commits = 0

    def add(self, value) -> None:
        self.added.append(value)

    def commit(self) -> None:
        self.commits += 1


def test_gap_lifecycle_is_fail_closed_until_healing_finishes() -> None:
    assert transition_gap_status("clear", "disconnect") == "open"
    assert transition_gap_status("open", "reconnect") == "healing"
    assert transition_gap_status("healing", "healed") == "healed"
    assert transition_gap_status("open", "healed") is None


@pytest.mark.asyncio
async def test_record_open_gap_persists_explicit_lifecycle_metadata() -> None:
    session = _Session()
    detected = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

    gap = await record_open_gap(session, "فملی", "TSETMC timeout", source="tsetmc", detected_at=detected)

    assert gap.symbol == "فملی"
    assert gap.status == "open"
    assert gap.source == "tsetmc"
    assert gap.detected_at == detected
    assert session.added == [gap]
    assert session.flushed == 1


@pytest.mark.asyncio
async def test_record_open_gap_preserves_explicit_instrument_scope() -> None:
    session = _Session()

    gap = await record_open_gap(
        session,
        "فملی",
        "TSETMC timeout",
        source="tsetmc",
        instrument_id="inst-fmelli",
    )

    assert gap.instrument_id == "inst-fmelli"


@pytest.mark.asyncio
async def test_healing_requires_resume_and_healed_through_timestamp() -> None:
    session = _Session()
    gap = type("Gap", (), {"status": "open", "resumed_at": None, "healed_through": None})()
    resumed = datetime(2026, 12, 4, 9, 5, tzinfo=UTC)
    healed = datetime(2026, 12, 4, 9, 6, tzinfo=UTC)

    await mark_gap_healing(session, gap, resumed_at=resumed)
    await mark_gap_healed(session, gap, healed_through=healed)

    assert gap.status == "healed"
    assert gap.resumed_at == resumed
    assert gap.healed_through == healed
    assert session.flushed == 2


@pytest.mark.asyncio
async def test_healing_cannot_release_an_open_gap_without_reconnect() -> None:
    session = _Session()
    gap = type("Gap", (), {"status": "open", "resumed_at": None, "healed_through": None})()

    with pytest.raises(GapTransitionError):
        await mark_gap_healed(session, gap, healed_through=datetime.now(UTC))


def test_fallback_failure_persists_an_open_gap() -> None:
    session = _SyncSession()

    def failed(_symbol: str):
        raise TimeoutError("source down")

    assert fetch_with_fallback(failed, failed, "فملی", session=session) == (None, "gap")
    assert len(session.added) == 1
    gap = session.added[0]
    assert isinstance(gap, DataGapModel)
    assert gap.status == "open"
    assert gap.detected_at is not None
    assert session.commits == 1
