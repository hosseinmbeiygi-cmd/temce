"""Onboarding refresh: all seven engine feeds, isolated failures, bounded quota."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from services.alert_engine import refresh as mod


class FakeSession:
    """Only the freshness probe issues SQL; sync calls are mocked on the service."""

    def __init__(self, stamps: dict[str, datetime | None] | None = None) -> None:
        self.stamps = stamps or {}

    async def execute(self, statement: Any, params: dict | None = None) -> Any:
        sql = str(statement)
        table = next((t for t in self.stamps if f"FROM {t}" in sql), None)
        value = self.stamps.get(table) if table else None
        return SimpleNamespace(scalar_one_or_none=lambda: value)


def report(*, ok: bool = True, skipped: bool = False, items: int = 1, outcome: str = "success") -> SimpleNamespace:
    return SimpleNamespace(success=ok, skipped=skipped, items_count=items, outcome=outcome)


class FakeService:
    fail: set[str] = set()  # configured by tests before the factory is invoked

    def __init__(self, client: Any, session: Any) -> None:
        self.calls: list[str] = []

    async def sync_symbol_detail(self, session: Any, symbol: str) -> Any:
        self.calls.append("details")
        if "details" in self.fail:
            raise RuntimeError("provider down")
        return report()

    async def sync_history_price(self, session: Any, symbol: str) -> Any:
        self.calls.append("history")
        if "history" in self.fail:
            raise RuntimeError("circuit breaker open")
        return report()

    async def sync_nav(self, session: Any, symbol: str) -> Any:
        self.calls.append("nav")
        return report()

    async def sync(self, **kwargs: Any) -> Any:
        self.calls.append("codal")
        return report()

    async def sync_all_symbols(self, session: Any) -> Any:
        self.calls.append("quote")
        return report(items=30)

    async def sync_options(self, session: Any) -> Any:
        self.calls.append("options")
        return report()

    async def sync_index(self, session: Any) -> Any:
        self.calls.append("index")
        return report()


@pytest.fixture
def svc(monkeypatch: pytest.MonkeyPatch) -> list[FakeService]:
    made: list[FakeService] = []
    FakeService.fail = set()

    def factory(client: Any, session: Any) -> FakeService:
        instance = FakeService(client, session)
        made.append(instance)
        return instance

    monkeypatch.setattr("brsapi.services.sync_service.BrsApiSyncService", factory)
    monkeypatch.setattr("brsapi.client.get_client", _fake_client)
    return made


async def _fake_client() -> object:
    return object()


def test_refresh_default_market_gate_is_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("jobs.market_hours.tehran_market_open_for_decision", lambda: False)
    monkeypatch.setattr(
        "jobs.market_hours.is_tehran_market_open",
        lambda: (_ for _ in ()).throw(AssertionError("legacy fail-open gate used")),
    )

    assert mod._default_market_open() is False


@pytest.mark.asyncio
async def test_all_seven_sources_are_attempted_when_stale(
    svc: list[FakeService], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def append_verified(session, monitor_id, symbol, **kwargs):
        assert monitor_id == "mon-1"
        return {"history": {"ok": True, "provider": "tsetmc", "items": 1}}

    monkeypatch.setattr("services.alert_engine.focus_refresh.refresh_for_monitor", append_verified)
    now = datetime.now(UTC)
    session = FakeSession({
        # > quote_closed_hours (100h) ⇒ genuinely stale, not merely "last session"
        "brsapi_symbol_snapshots": now - timedelta(days=6),
        "brsapi_option_snapshots": now - timedelta(days=6),
        "brsapi_index_values": now - timedelta(days=6),
    })
    out = await mod.refresh_symbol_tables(session, "موج", category="leveraged_fund",
                                          now=now, market_open=False, client=object(), monitor_id="mon-1")
    assert set(out["sources"]) == set(mod.SOURCE_TABLES)
    assert out["ok_sources"] == 7
    assert out["sources"]["history"]["provider"] == "tsetmc"
    # History must bypass the legacy replace-and-delete updater.
    assert set(svc[0].calls) == {"details", "nav", "codal", "quote", "options", "index"}


@pytest.mark.asyncio
async def test_one_failed_feed_does_not_block_the_other_six(svc: list[FakeService]) -> None:
    FakeService.fail = {"details", "history"}  # configured before the factory runs
    now = datetime.now(UTC)
    out = await mod.refresh_symbol_tables(FakeSession(), "موج", category="leveraged_fund",
                                          now=now, market_open=False, client=object())
    assert out["sources"]["details"]["ok"] is False
    assert out["sources"]["history"]["ok"] is False
    assert "history" not in svc[0].calls
    assert out["sources"]["nav"]["ok"] is True
    assert {"codal", "quote", "options", "index"} <= set(svc[0].calls)


@pytest.mark.asyncio
async def test_fresh_market_wide_feeds_are_skipped_to_save_quota(svc: list[FakeService]) -> None:
    now = datetime.now(UTC)
    session = FakeSession({
        "brsapi_symbol_snapshots": now - timedelta(minutes=2),
        "brsapi_option_snapshots": now - timedelta(minutes=2),
        "brsapi_index_values": now - timedelta(minutes=2),  # within closed-hours window
    })
    out = await mod.refresh_symbol_tables(session, "موج", category="leveraged_fund",
                                          now=now, market_open=False, client=object())
    assert out["sources"]["quote"]["skipped"] is True
    assert out["sources"]["options"]["skipped"] is True
    assert out["sources"]["index"]["skipped"] is True
    assert not ({"quote", "options", "index"} & set(svc[0].calls))


@pytest.mark.asyncio
async def test_non_fund_does_not_fetch_nav(svc: list[FakeService]) -> None:
    out = await mod.refresh_symbol_tables(FakeSession(), "فولاد", category="equity",
                                          now=datetime.now(UTC), market_open=False, client=object())
    assert out["sources"]["nav"]["skipped"] is True
    assert "nav" not in svc[0].calls
