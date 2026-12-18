from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.alert_engine import focus_refresh as mod
from services.alert_engine.focus import FocusSymbol
from services.focus_official_provider import FocusProviderError

DAY = date(2026, 12, 8)
FOCUS = FocusSymbol("ABC", "1234", "1234", "stock")
BATCH = SimpleNamespace(bars=[SimpleNamespace(history_values=lambda: {"gregorian_date": DAY})])


@pytest.mark.parametrize(("ins_id", "instrument_id"), [(None, None), ("", ""), (None, "")])
async def test_name_only_existing_history_does_not_count_as_verified(ins_id, instrument_id):
    session = SimpleNamespace(execute=AsyncMock(
        return_value=SimpleNamespace(all=lambda: [(DAY, ins_id, instrument_id)]),
    ))

    with pytest.raises(FocusProviderError, match="unverified_existing_instrument"):
        await mod._append_history(session, FOCUS, BATCH)

    assert session.execute.await_count == 1


@pytest.mark.parametrize(("ins_id", "instrument_id"), [("1234", None), (None, "1234"), ("1234", "1234")])
async def test_exact_existing_history_is_reused_without_writes(ins_id, instrument_id):
    session = SimpleNamespace(execute=AsyncMock(
        return_value=SimpleNamespace(all=lambda: [(DAY, ins_id, instrument_id)]),
    ))

    assert await mod._append_history(session, FOCUS, BATCH) == 0
    assert session.execute.await_count == 1


async def test_refresh_does_not_report_unidentified_history_fresh(monkeypatch):
    session = SimpleNamespace(execute=AsyncMock(
        return_value=SimpleNamespace(all=lambda: [(DAY, None, None)]),
    ))
    monkeypatch.setattr(mod, "session_dates", lambda _: (DAY, DAY))
    monkeypatch.setattr(mod, "_lock", AsyncMock(return_value=True))
    monkeypatch.setattr(mod, "_next_daily_attempt", {})

    async def append_daily(db, target, now, completed):
        assert completed == DAY
        return {"ok": True, "items": await mod._append_history(db, target, BATCH)}

    monkeypatch.setattr(mod, "_daily", append_daily)

    report = await mod.refresh_focus_symbol(
        session, FOCUS, now=datetime(2026, 12, 8, 12, tzinfo=UTC), quote=False,
    )

    assert report == {"history": {"ok": False, "detail": "unverified_existing_instrument"}}
    assert session.execute.await_count == 1
