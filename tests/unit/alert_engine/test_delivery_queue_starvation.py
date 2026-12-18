"""Regression for the P0 delivery-queue starvation (audit 2026-12-01).

``deliver_pending`` used to select rows by state only and apply each user's attempt
budget *after* ``LIMIT``. A backlog of rows already past every channel's budget
therefore filled the whole batch, and a fresh notification behind them was never
handed to a sender — the queue looked "successful" with zero sends, forever.

These tests drive the real ``deliver_pending`` (no queue logic is re-implemented
here) against an isolated PostgreSQL database. They are skipped unless
``ALERT_TEST_DATABASE_URL`` points at a throw-away database; the application
database is refused outright.

    createdb temce_alert_test
    $env:ALERT_TEST_DATABASE_URL = "postgresql+asyncpg://...@127.0.0.1:5432/temce_alert_test"
    .\\venv\\Scripts\\python.exe -m pytest tests/unit/alert_engine/test_delivery_queue_starvation.py -q

The schema is created on demand and every test starts from empty tables, so the
database may be reused between runs. ``audit/alerts-detail/tests/run_queue_test.py``
performs the database/URL preparation above (credentials come from ``.env`` and are
never printed).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from core.config import settings as app_settings
from models.alert_engine import AlertEngineSettingsModel, AlertNotificationModel
from services.alert_engine import notifier
from services.alert_engine.settings import EngineSettings, NotificationPrefs

USER = "usr_queue_test"
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
URL_ENV = "ALERT_TEST_DATABASE_URL"


@pytest.fixture(scope="module")
def database_url() -> str:
    url = os.environ.get(URL_ENV, "").strip()
    if not url:
        pytest.skip(f"{URL_ENV} is not set; point it at a throw-away PostgreSQL database")
    if "test" not in url.rsplit("/", 1)[-1]:
        pytest.fail(f"{URL_ENV} must name a database containing 'test', refusing to run: {url.rsplit('/', 1)[-1]}")
    if url == app_settings.database_url_async:
        pytest.fail(f"{URL_ENV} is the application database; refusing to write test rows there")
    return url


@pytest.fixture(scope="module")
async def engine(database_url: str):
    eng = create_async_engine(database_url)
    async with eng.begin() as conn:
        await conn.run_sync(lambda c: AlertNotificationModel.__table__.create(c, checkfirst=True))
        await conn.run_sync(lambda c: AlertEngineSettingsModel.__table__.create(c, checkfirst=True))
    yield eng
    await eng.dispose()


@pytest.fixture
async def session(engine):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        await s.execute(text("TRUNCATE alert_notifications, alert_engine_settings"))
        await s.commit()
        yield s


class Recorder:
    """Fake provider: records (channel, chat_id, text). Never touches the network."""

    def __init__(self, calls: list[tuple[str, str, str]], channel: str) -> None:
        self.calls, self.channel = calls, channel

    def factory(self, _token: str, chat_id: str):
        async def send(text_: str):
            self.calls.append((self.channel, chat_id, text_))
            return type("R", (), {"success": True, "error": None})()

        return type("S", (), {"send": staticmethod(send)})()


@pytest.fixture
def tokens(monkeypatch):
    monkeypatch.setattr(app_settings, "telegram_bot_token", "TEST:TOKEN", raising=False)
    monkeypatch.setattr(app_settings, "bale_bot_token", "TEST:BALE", raising=False)
    monkeypatch.setattr(notifier, "_chat_id_for", _linked("telegram-chat"))
    monkeypatch.setattr(notifier, "_bale_chat_id_for", _linked("bale-chat"))


def _linked(chat_id: str):
    async def _get(_session, _user_id: str) -> str:
        return chat_id

    return _get


async def _prefs(session, user: str = USER, **overrides) -> None:
    prefs = NotificationPrefs(telegram_enabled=True, bale_enabled=True, **overrides)
    session.add(AlertEngineSettingsModel(
        user_id=user, version=1, approved_by="test",
        settings=json.dumps(EngineSettings(notifications=prefs).to_dict(), ensure_ascii=False),
        created_at=NOW - timedelta(days=1)))
    await session.flush()


def _row(nid: str, *, created: datetime, title: str, user: str = USER,
         telegram_state: str = "queued", telegram_attempts: int = 0,
         bale_state: str = "queued", bale_attempts: int = 0) -> AlertNotificationModel:
    return AlertNotificationModel(
        id=nid, user_id=user, monitor_id=None, analysis_id=None, symbol="فولاد",
        severity="material_change", event_type="state_changed", title=title, body="b",
        dedupe_key=f"dedupe:{nid}", created_at=created, valid_until=None,
        telegram_state=telegram_state, telegram_attempts=telegram_attempts,
        bale_state=bale_state, bale_attempts=bale_attempts, acknowledged_at=None)


async def _deliver(session, **kwargs):
    calls: list[tuple[str, str, str]] = []
    stats = await notifier.deliver_pending(
        session, now=NOW,
        sender_factory=Recorder(calls, "telegram").factory,
        bale_sender_factory=Recorder(calls, "bale").factory,
        **kwargs)
    await session.commit()
    return stats, calls


async def _load(session, nid: str) -> AlertNotificationModel:
    session.expire_all()
    return await session.get(AlertNotificationModel, nid)


async def test_drained_rows_do_not_starve_a_fresh_notification(session, tokens) -> None:
    """60 rows past every budget + 1 fresh row: the fresh one must go out in ONE pass."""
    await _prefs(session)
    for i in range(60):
        session.add(_row(f"old{i:02d}", created=NOW - timedelta(hours=48) + timedelta(minutes=i),
                         title=f"old-{i}", telegram_state="failed", telegram_attempts=3,
                         bale_state="failed", bale_attempts=3))
    session.add(_row("fresh", created=NOW - timedelta(minutes=1), title="fresh-notification"))
    await session.commit()

    stats, calls = await _deliver(session, max_attempts=5)

    assert calls, "the fresh notification never reached a sender: the batch was starved by drained rows"
    assert any("fresh-notification" in text_ for _, _, text_ in calls)
    fresh = await _load(session, "fresh")
    assert (fresh.telegram_state, fresh.bale_state) == ("accepted", "accepted")
    assert stats["accepted"] == 1 and stats["bale_accepted"] == 1

    drained = await _load(session, "old00")
    assert (drained.telegram_state, drained.telegram_attempts) == ("failed", 3)
    assert (drained.bale_state, drained.bale_attempts) == ("failed", 3)


async def test_exhausted_telegram_leaves_bale_deliverable(session, tokens) -> None:
    await _prefs(session)
    session.add(_row("mixed", created=NOW - timedelta(minutes=2), title="mixed-row",
                     telegram_state="failed", telegram_attempts=3, bale_state="queued", bale_attempts=0))
    await session.commit()

    stats, calls = await _deliver(session, max_attempts=5)

    assert [channel for channel, _, _ in calls] == ["bale"]
    row = await _load(session, "mixed")
    assert (row.telegram_state, row.telegram_attempts) == ("failed", 3)
    assert (row.bale_state, row.bale_attempts) == ("accepted", 1)


async def test_exhausted_bale_leaves_telegram_deliverable(session, tokens) -> None:
    await _prefs(session)
    session.add(_row("mirror", created=NOW - timedelta(minutes=2), title="mirror-row",
                     telegram_state="queued", telegram_attempts=0, bale_state="failed", bale_attempts=3))
    await session.commit()

    stats, calls = await _deliver(session, max_attempts=5)

    assert [channel for channel, _, _ in calls] == ["telegram"]
    row = await _load(session, "mirror")
    assert (row.telegram_state, row.telegram_attempts) == ("accepted", 1)
    assert (row.bale_state, row.bale_attempts) == ("failed", 3)


async def test_non_standard_budgets_select_exactly_what_the_send_loop_allows(session, tokens) -> None:
    """telegram budget 1, bale budget 5, batch bound 4 — SQL selection must agree."""
    await _prefs(session, telegram_max_attempts=1, bale_max_attempts=5)
    session.add(_row("tg_done", created=NOW - timedelta(minutes=3), title="ROW-TG-DONE",
                     telegram_state="failed", telegram_attempts=1, bale_state="queued", bale_attempts=0))
    session.add(_row("bale_done", created=NOW - timedelta(minutes=2), title="ROW-BALE-DONE",
                     telegram_state="queued", telegram_attempts=0, bale_state="failed", bale_attempts=4))
    await session.commit()

    stats, calls = await _deliver(session, max_attempts=4)

    sent_tg = [text_ for channel, _, text_ in calls if channel == "telegram"]
    sent_bale = [text_ for channel, _, text_ in calls if channel == "bale"]
    assert len(sent_tg) == 1 and "ROW-BALE-DONE" in sent_tg[0]
    assert len(sent_bale) == 1 and "ROW-TG-DONE" in sent_bale[0]

    tg_done = await _load(session, "tg_done")
    assert (tg_done.telegram_state, tg_done.telegram_attempts) == ("failed", 1)
    assert (tg_done.bale_state, tg_done.bale_attempts) == ("accepted", 1)

    bale_done = await _load(session, "bale_done")
    assert (bale_done.telegram_state, bale_done.telegram_attempts) == ("accepted", 1)
    assert (bale_done.bale_state, bale_done.bale_attempts) == ("failed", 4)


async def test_one_users_drained_backlog_does_not_starve_another_users_row(session, tokens) -> None:
    """The batch is shared across accounts: one user's dead backlog must not fill it."""
    await _prefs(session)
    await _prefs(session, user="usr_other")
    for i in range(60):
        session.add(_row(f"bulk{i:02d}", created=NOW - timedelta(hours=48) + timedelta(minutes=i),
                         title=f"bulk-{i}", telegram_state="failed", telegram_attempts=3,
                         bale_state="failed", bale_attempts=3))
    session.add(_row("other_fresh", created=NOW - timedelta(minutes=1), title="other-user-fresh",
                     user="usr_other"))
    await session.commit()

    stats, calls = await _deliver(session, max_attempts=5)

    assert calls and all("other-user-fresh" in text_ for _, _, text_ in calls)
    fresh = await _load(session, "other_fresh")
    assert (fresh.telegram_state, fresh.bale_state) == ("accepted", "accepted")
    assert stats["accepted"] == 1 and stats["bale_accepted"] == 1


async def test_user_without_saved_prefs_uses_the_default_budget(session, tokens) -> None:
    """No settings row: the SQL default must equal ``NotificationPrefs()``'s budget."""
    default = NotificationPrefs().telegram_max_attempts
    session.add(_row("at_default", created=NOW - timedelta(minutes=5), title="exhausted-default",
                     user="usr_no_prefs", telegram_state="failed", telegram_attempts=default,
                     bale_state="failed", bale_attempts=default))
    session.add(_row("under_default", created=NOW - timedelta(minutes=4), title="eligible-default",
                     user="usr_no_prefs", telegram_state="failed", telegram_attempts=default - 1,
                     bale_state="failed", bale_attempts=default - 1))
    await session.commit()

    stats, calls = await _deliver(session, max_attempts=default + 2)

    assert [text_ for _, _, text_ in calls] and all("eligible-default" in t for _, _, t in calls)
    drained = await _load(session, "at_default")
    assert (drained.telegram_state, drained.telegram_attempts) == ("failed", default)
    assert (drained.bale_state, drained.bale_attempts) == ("failed", default)
