"""Exact tenant scope for background Alerts analysis and notifications."""
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core import database
from jobs.definitions.alert_jobs import MonitorAlertInstrumentsJob
from jobs.job_context import JobContext
from models.alert_engine import (
    AlertAnalysisModel,
    AlertEngineSettingsModel,
    AlertLedgerEntryModel,
    AlertMonitorModel,
    AlertNotificationModel,
)
from models.base import Base
from services.alert_engine import data, focus_refresh, notifier, onboarding, refresh
from services.alert_engine import engine as engine_module
from services.alert_engine.engine import AlertEngine
from services.alert_engine.settings import EngineSettings

_OWNER = "same-user"
_A = "tenant-a"
_B = "tenant-b"


@pytest.fixture
async def db(monkeypatch):
    bind = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with bind.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=[
            model.__table__ for model in (
                AlertAnalysisModel, AlertEngineSettingsModel, AlertLedgerEntryModel,
                AlertMonitorModel, AlertNotificationModel,
            )
        ]))
    maker = async_sessionmaker(bind, expire_on_commit=False)
    async with maker() as session:
        session.add_all([
            AlertMonitorModel(id="mon-a", user_id=_OWNER, tenant_id=_A, symbol="AAA", supported=True),
            AlertMonitorModel(id="mon-b", user_id=_OWNER, tenant_id=_B, symbol="AAA", supported=True),
            AlertMonitorModel(id="legacy", user_id=_OWNER, tenant_id=None, symbol="LGC"),
            AlertMonitorModel(id="removed", user_id=_OWNER, tenant_id=_A, symbol="OLD", status="removed"),
            AlertMonitorModel(id="bad", user_id=_OWNER, tenant_id=" ", symbol="BAD"),
            AlertLedgerEntryModel(id="own-b", user_id=_OWNER, tenant_id=_B, symbol="AAA",
                                  entry_type="buy", executed_at=datetime.now(UTC)),
        ])
        for index, (tenant, version) in enumerate([(_A, 2), (_B, 17), (None, 7)], 1):
            settings = EngineSettings().to_dict()
            if tenant == _A:
                settings["freshness"]["quote_open_seconds"] = 60
            session.add(AlertEngineSettingsModel(id=index, user_id=_OWNER, tenant_id=tenant,
                                                 version=version, settings=json.dumps(settings)))
        await session.commit()
    monkeypatch.setattr(database, "async_session_factory", maker)
    try:
        yield maker
    finally:
        await bind.dispose()


@pytest.fixture
def fake_market(monkeypatch):
    # Real scoped table reads, analysis persistence, and emit call. No network.
    async def resolve(_session, symbol, _now, **kwargs):
        return {"symbol": symbol, "ins_id": "37281199178613855", "isin": "IRO1CIDC0001",
                "name": "set", "category": "stock", "supported": True}
    def coverage(status):
        return {"status": status, "detail": "fixture"}
    async def collect(*args):
        return {"coverage": {"quote": coverage("missing"), "related_options": coverage("missing")},
                "snapshot": None, "options_rows": [], "options_stamp": None, "nav": None, "disclosures": []}
    market = {"coverage": coverage("valid"), "breadth": {}, "data_state": "ok", "equal_weight_change_pct": 0}
    def recommend(inputs):
        return {"state": "watch", "state_label": "Watch", "subject": "new_position",
                "valid_until": (inputs["now"] + timedelta(hours=1)).isoformat(), "reasons": ["fixture"]}
    async def notify(session, **values):
        session.add(AlertNotificationModel(
            id=f"ntf-{values['monitor_id']}", monitor_id=values["monitor_id"],
            user_id=values["user_id"], tenant_id=values["tenant_id"],
            severity=values["severity"], event_type=values["event_type"],
            title=values["title"], dedupe_key=values["dedupe_key"],
        ))
    monkeypatch.setattr(data, "resolve_identity", resolve)
    monkeypatch.setattr(data, "collect", collect)
    monkeypatch.setattr(data, "load_market", AsyncMock(return_value=market))
    monkeypatch.setattr(engine_module.options_view, "summarize", lambda *args, **kwargs: {})
    monkeypatch.setattr(engine_module.regime_mod, "classify", lambda *args, **kwargs: {"regime": "neutral"})
    monkeypatch.setattr(engine_module.decision, "build", recommend)
    monkeypatch.setattr(notifier, "notify", notify)
    monkeypatch.setattr(notifier, "drain_pending_durable", AsyncMock(return_value={}))
    monkeypatch.setattr(focus_refresh, "refresh_priority_cycle", AsyncMock(return_value={}))
    monkeypatch.setattr(AlertEngine, "_changes", staticmethod(lambda *args: []))
    monkeypatch.setattr(AlertEngine, "portfolio", AsyncMock(return_value={
        "positions": [], "blocked_new_entries": False, "cash_toman": 1, "equity_toman": 1,
        "exposure_pct": 0, "equity_complete": True,
    }))


@pytest.mark.asyncio
async def test_unscoped_lookup_is_legacy_only_and_worker_resolution_fails_closed(db):
    async with db() as session:
        assert await AlertEngine.for_active_monitor(session, "not-found") is None
        assert await AlertEngine.for_active_monitor(session, "removed") is None
        assert await AlertEngine.for_active_monitor(session, "bad") is None
        scoped = await AlertEngine.for_active_monitor(session, "legacy")
        assert scoped and scoped[0].tenant_id is None
        assert (await scoped[0].get_settings(_OWNER))[1] == 7
        assert await AlertEngine(session).analyze("mon-a") is None
        assert await AlertEngine(session, tenant_id=_B).analyze("mon-a") is None


@pytest.mark.asyncio
async def test_worker_analysis_and_notifications_are_visible_in_owner_tenant(db, fake_market):
    async with db() as session:
        assert await AlertEngine(session).active_monitor_ids() == [("mon-b", True), ("mon-a", False)]
    result = await MonitorAlertInstrumentsJob().execute(JobContext("job-1", "test"))
    assert result.success
    assert result.data["analyzed"] == 2 and result.data["errors"] == 0
    policies = [call.args[1].quote_open_seconds for call in data.load_market.await_args_list]
    assert policies == [300, 60]  # default shared load and a stricter tenant load
    async with db() as session:
        analyses = (await session.execute(select(AlertAnalysisModel))).scalars().all()
        assert {(a.monitor_id, a.tenant_id, a.settings_version) for a in analyses} == {
            ("mon-a", _A, 2), ("mon-b", _B, 17),
        }
        engine = AlertEngine(session, tenant_id=_A)
        monitor = await engine.get_monitor(_OWNER, "mon-a")
        assert monitor["report"]["audit"]["settings_version"] == 2
        notifications = await engine.list_notifications(_OWNER)
        assert [n["id"] for n in notifications] == ["ntf-mon-a"]


@pytest.mark.asyncio
async def test_onboarding_uses_stored_identity_and_exact_tenant(db, fake_market, monkeypatch):
    real_refresh = AsyncMock(return_value=None)
    monkeypatch.setattr(refresh, "refresh_symbol_tables", real_refresh)
    await onboarding._refresh_and_analyze("not-found", "caller", "unsupported")
    real_refresh.assert_not_awaited()
    await onboarding._refresh_and_analyze("mon-a", "caller", "unsupported")
    real_refresh.assert_awaited_once()
    _, symbol = real_refresh.await_args.args
    assert symbol == "AAA"
    assert real_refresh.await_args.kwargs["category"] == "unknown"
    async with db() as session:
        record = (await session.execute(select(AlertAnalysisModel))).scalar_one()
        assert (record.monitor_id, record.tenant_id, record.settings_version) == ("mon-a", _A, 2)



@pytest.mark.asyncio
async def test_active_monitors_try_oldest_first_within_risk_tier(db):
    now = datetime(2026, 12, 8, tzinfo=UTC)
    async with db() as session:
        (await session.get(AlertMonitorModel, "mon-a")).last_analyzed_at = now
        (await session.get(AlertMonitorModel, "mon-b")).last_analyzed_at = now
        session.add_all([
            AlertMonitorModel(id="tie-b", user_id=_OWNER, tenant_id=_A, symbol="ZZB",
                              supported=True, last_analyzed_at=now - timedelta(days=2)),
            AlertMonitorModel(id="tie-a", user_id=_OWNER, tenant_id=_A, symbol="ZZA",
                              supported=True, last_analyzed_at=now - timedelta(days=2)),
            AlertMonitorModel(id="not-yet", user_id=_OWNER, tenant_id=_A, symbol="ZZN", supported=True),
        ])
        await session.commit()
        assert await AlertEngine(session).active_monitor_ids() == [
            ("mon-b", True), ("not-yet", False), ("tie-a", False), ("tie-b", False), ("mon-a", False),
        ]
        (await session.get(AlertMonitorModel, "not-yet")).last_analyzed_at = now + timedelta(minutes=2)
        await session.commit()
        assert await AlertEngine(session).active_monitor_ids() == [
            ("mon-b", True), ("tie-a", False), ("tie-b", False), ("mon-a", False), ("not-yet", False),
        ]
