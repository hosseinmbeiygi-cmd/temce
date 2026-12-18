"""The alert engine must use the fail-closed Tehran market gate by default."""

from __future__ import annotations

from services.alert_engine import engine


def test_default_market_open_uses_fail_closed_gate(monkeypatch) -> None:
    monkeypatch.setattr("jobs.market_hours.tehran_market_open_for_decision", lambda: False)
    monkeypatch.setattr(
        "jobs.market_hours.is_tehran_market_open",
        lambda: (_ for _ in ()).throw(AssertionError("legacy fail-open gate used")),
    )

    assert engine._default_market_open() is False


def test_unreadable_kill_switch_blocks_new_entries(monkeypatch) -> None:
    """A failed emergency-control read must never release signal issuance."""

    class BrokenKillSwitch:
        def is_killed(self) -> bool:
            raise RuntimeError("redis state unavailable")

    monkeypatch.setattr("services.kill_switch.KillSwitch", BrokenKillSwitch)

    assert engine._kill_switch_on() is True
