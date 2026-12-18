"""Run the real delivery loop with isolated sessions/senders; no live I/O."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from sqlalchemy.dialects import postgresql

from core.config import settings
from services.alert_engine import notifier
from services.alert_engine.settings import EngineSettings, NotificationPrefs

NOW = datetime(2026, 12, 6, 20, tzinfo=UTC)  # 23:30 Tehran


def notification(tenant_id=None, **changes):
    values = {
        "id": "test-notification",
        "user_id": "same-user",
        "tenant_id": tenant_id,
        "monitor_id": None,
        "symbol": "TEST",
        "severity": "risk_warning",
        "title": "test alert " + str(tenant_id),
        "body": "sample body",
        "created_at": NOW - timedelta(minutes=10),
        "valid_until": None,
    }
    for channel in ("telegram", "bale"):
        values.update({f"{channel}_state": "queued", f"{channel}_attempts": 0,
                       f"{channel}_at": None, f"{channel}_error": None})
    return SimpleNamespace(**(values | changes))


class Session:
    def __init__(self, rows, prefs):
        self.rows = rows
        self.prefs = prefs
        self.selection = None
        self.selection_params = None
        self.lookups = []
        self.flush = AsyncMock()

    async def execute(self, stmt):
        sql = stmt.compile(dialect=postgresql.dialect())
        if self.selection is None:
            self.selection = str(sql)
            self.selection_params = sql.params
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: self.rows))
        assert "alert_engine_settings.tenant_id IS NOT DISTINCT FROM" in str(sql)
        account = (sql.params["user_id_1"], sql.params.get("tenant_id_1"))
        self.lookups.append(account)
        prefs = self.prefs[account]
        data = json.dumps(EngineSettings(notifications=prefs).to_dict()) if isinstance(prefs, NotificationPrefs) else prefs
        return SimpleNamespace(scalar_one_or_none=lambda: data)


async def deliver(monkeypatch, rows, prefs, *, telegram_error=None, chat_lookup_error=None, **scope):
    session = Session(rows, prefs)
    calls = []
    monkeypatch.setattr(settings, "telegram_bot_token", "a-fake:secret")
    monkeypatch.setattr(settings, "bale_bot_token", "b-fake:secret")
    monkeypatch.setattr(notifier, "_chat_id_for",
                        AsyncMock(return_value="telegram-chat", side_effect=chat_lookup_error))
    monkeypatch.setattr(notifier, "_bale_chat_id_for", AsyncMock(return_value="bale-chat"))

    def sender_factory(token, chat):
        async def send(body):
            calls.append((chat, body))
            if chat == "telegram-chat" and telegram_error:
                if isinstance(telegram_error, Exception):
                    raise telegram_error
                raise RuntimeError(telegram_error)
            return SimpleNamespace(success=True, error=None)
        return SimpleNamespace(send=send)

    stats = await notifier.deliver_pending(session, now=NOW, sender_factory=sender_factory,
                                           bale_sender_factory=sender_factory, **scope)
    session.flush.assert_awaited_once()
    return session, stats, calls


async def test_global_drain_matches_tenant_budget_and_does_not_share_cached_preferences(monkeypatch):
    legacy = notification(bale_state="not_requested")
    tg = notification("tenant-a")
    bale = notification("tenant-b")
    session, stats, calls = await deliver(
        monkeypatch, [legacy, tg, bale], {
            ("same-user", None): None,
            ("same-user", "tenant-a"): NotificationPrefs(telegram_enabled=True),
            ("same-user", "tenant-b"): NotificationPrefs(bale_enabled=True),
        },
    )
    assert session.selection.count(
        "alert_engine_settings.tenant_id IS NOT DISTINCT FROM alert_notifications.tenant_id"
    ) >= 2
    assert "FOR UPDATE SKIP LOCKED" in session.selection
    assert session.lookups == [("same-user", None), ("same-user", "tenant-a"), ("same-user", "tenant-b")]
    assert [chat for chat, _ in calls] == ["telegram-chat", "bale-chat"]
    assert tg.telegram_state == bale.bale_state == "accepted"
    assert tg.bale_state == bale.telegram_state == legacy.telegram_state == "not_requested"
    assert stats["telegram_disabled"] == 2 and stats["bale_disabled"] == 1


async def test_quiet_hours_at_dispatch_suppress_pending_unless_critical_opted_in(monkeypatch):
    regular = notification("tenant-a")
    critical = notification("tenant-a", severity="critical")
    _, stats, calls = await deliver(monkeypatch, [regular, critical], {
        ("same-user", "tenant-a"): NotificationPrefs(
            telegram_enabled=True, bale_enabled=True, quiet_start="22:00", quiet_end="07:00",
            critical_during_quiet=True),
    })
    assert all(chat in ("telegram-chat", "bale-chat") for chat, _ in calls) and len(calls) == 2
    assert regular.telegram_state == regular.bale_state == "suppressed_quiet"
    assert regular.telegram_attempts == regular.bale_attempts == 0
    assert critical.telegram_state == critical.bale_state == "accepted"
    assert stats["telegram_suppressed_quiet"] == stats["bale_suppressed_quiet"] == 1


async def test_expired_opportunity_preserves_other_channels_terminal_state(monkeypatch):
    accepted = notification(valid_until=NOW, severity="opportunity", telegram_state="accepted",
                            telegram_attempts=1, telegram_at=NOW - timedelta(minutes=1))
    not_requested = notification(valid_until=NOW - timedelta(seconds=1), severity="opportunity",
                                 bale_state="not_requested")
    session, stats, calls = await deliver(monkeypatch, [accepted, not_requested], {})
    assert session.lookups == calls == []
    assert accepted.telegram_state == "accepted" and accepted.telegram_error is None
    assert accepted.telegram_attempts == 1
    assert accepted.bale_state == not_requested.telegram_state == "suppressed_stale"
    assert not_requested.bale_state == "not_requested"
    assert stats["suppressed_stale"] == 2
    assert stats["telegram_suppressed_stale"] == stats["bale_suppressed_stale"] == 1


async def test_sender_error_redacts_both_token_formats_and_other_channel_succeeds(monkeypatch):
    row = notification()
    _, _, calls = await deliver(
        monkeypatch, [row], {("same-user", None): NotificationPrefs(telegram_enabled=True, bale_enabled=True)},
        telegram_error="https://example.invalid/bota-fake%3asecret a-fake:secret",
    )
    assert len(calls) == 2
    assert row.telegram_state == "uncertain" and row.bale_state == "accepted"
    assert "secret" not in row.telegram_error
    assert "<redacted>" in row.telegram_error


async def test_invalid_notification_preference_object_fails_closed(monkeypatch):
    row = notification()
    _, _, calls = await deliver(monkeypatch, [row], {("same-user", None): '{"notifications": ["bad"]}'})
    assert calls == []
    assert row.telegram_state == row.bale_state == "not_requested"


def test_invalid_retry_budget_defaults_without_integer_casting_untrusted_shapes():
    values = ["2", True, None, 2.5, 10**30]
    assert [notifier._attempts_or_default(x, 3) for x in values] == [3] * len(values)
    assert notifier._attempts_or_default(2, 3) == 2


async def test_exact_connection_test_does_not_read_routine_prefs_or_send_the_other_channel(monkeypatch):
    row = notification("tenant-a", event_type="telegram_test", bale_state="queued")
    session, stats, calls = await deliver(
        monkeypatch, [row], {}, user_id="same-user", tenant_id="tenant-a",
        notification_id="test-notification", channel="telegram", max_attempts=5, limit=999,
    )
    assert session.lookups == []
    assert session.selection_params["id_1"] == "test-notification"
    assert session.selection_params["event_type_1"] == "telegram_test"
    assert session.selection_params["user_id_1"] == "same-user"
    assert session.selection_params["tenant_id_1"] == "tenant-a"
    assert "alert_notifications.bale_state IN" not in session.selection
    assert row.telegram_state == "accepted" and row.bale_state == "queued"
    assert [chat for chat, _ in calls] == ["telegram-chat"]
    assert stats["accepted"] == 1 and stats["bale_accepted"] == 0


async def test_connection_test_refuses_unscoped_dispatch():
    import pytest

    session = AsyncMock()
    with pytest.raises(ValueError, match="notification id and owner"):
        await notifier.deliver_pending(session, now=NOW, channel="bale", notification_id="test")
    session.execute.assert_not_called()


async def test_chat_lookup_failure_is_retryable_and_does_not_block_the_other_channel(monkeypatch):
    row = notification()
    _, stats, calls = await deliver(
        monkeypatch, [row], {("same-user", None): NotificationPrefs(telegram_enabled=True, bale_enabled=True)},
        chat_lookup_error=RuntimeError("database temporarily unavailable"),
    )
    assert row.telegram_state == "failed" and row.telegram_attempts == 1
    assert row.telegram_error == "linked Telegram chat could not be read"
    assert row.bale_state == "accepted"
    assert [chat for chat, _ in calls] == ["bale-chat"]
    assert stats["failed"] == 1 and stats["not_configured"] == 0


async def test_retry_uses_cooldown_without_resending_accepted_channel(monkeypatch):
    attempted = NOW - timedelta(seconds=30)
    pending = notification(telegram_state="failed", telegram_at=attempted,
                           telegram_attempts=1, bale_state="accepted", bale_attempts=1)
    prefs = {("same-user", None): NotificationPrefs(telegram_enabled=True, bale_enabled=True)}
    session, _, calls = await deliver(monkeypatch, [pending], prefs)
    assert calls == []  # intentionally mocked row despite SQL cooldown
    assert "alert_notifications.telegram_at <=" in session.selection
    pending.telegram_at = NOW - notifier.RETRY_DELAY
    _, stats, calls = await deliver(monkeypatch, [pending], prefs)
    assert [chat for chat, _ in calls] == ["telegram-chat"]
    assert stats["accepted"] == 1 and pending.telegram_attempts == 2 and pending.bale_attempts == 1


async def test_definitely_unsent_channel_can_retry_but_read_timeout_stays_uncertain(monkeypatch):
    prefs = {("same-user", None): NotificationPrefs(telegram_enabled=True, bale_enabled=True)}
    retryable = notification(bale_state="not_requested")
    uncertain = notification(bale_state="not_requested")
    _, stats, _ = await deliver(monkeypatch, [retryable], prefs, telegram_error=httpx.ConnectError("unavailable"))
    assert retryable.telegram_state == "failed" and stats["failed"] == 1
    _, stats, _ = await deliver(monkeypatch, [uncertain], prefs, telegram_error=httpx.ReadTimeout("no response"))
    assert uncertain.telegram_state == "uncertain" and stats["telegram_uncertain"] == 1
    uncertain.telegram_at = NOW - timedelta(days=1)
    _, _, calls = await deliver(monkeypatch, [uncertain], prefs)
    assert calls == []  # deliberately supplied terminal row does not replay


class ProviderInterrupted(BaseException):
    pass


class ClaimStore:
    """Fake isolated DB and provider, recording durable order of operations."""

    def __init__(self, row):
        self.row = row
        self.commits = []
        self.network = []

    def factory(self):
        return ClaimSession(self)

    def sender_for(self, channel, interrupt=False):
        async def send(_body):
            assert self.commits[-1][channel] == "sending"
            self.network.append(channel)
            if interrupt:
                raise ProviderInterrupted
            return SimpleNamespace(success=True)

        return lambda _token, _chat: SimpleNamespace(send=send)


class ClaimSession:
    def __init__(self, store):
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def commit(self):
        self.store.commits.append({c: getattr(self.store.row, f"{c}_state") for c in ("telegram", "bale")})

    async def flush(self):
        pass

    async def execute(self, stmt):
        pg = stmt.compile(dialect=postgresql.dialect())
        sql, params, row = str(pg), pg.params, self.store.row
        if sql.startswith("UPDATE"):
            key = "telegram" if "telegram_state" in params else "bale"
            state_name, at_name = f"{key}_state", f"{key}_at"
            where_at = f"{key}_at_1"
            if params[state_name] == "uncertain":
                assert "FOR UPDATE SKIP LOCKED" in sql and f"alert_notifications.{at_name} <=" in sql
                at = getattr(row, at_name)
                if getattr(row, state_name) != "sending" or (at is not None and at > params[where_at]):
                    return SimpleNamespace(rowcount=0)
            else:
                assert f"alert_notifications.{key}_attempts =" in sql
                attempts_name = f"{key}_attempts"
                if (getattr(row, at_name) != params[where_at]
                        or getattr(row, state_name) != "sending"
                        or getattr(row, attempts_name) != params[f"{attempts_name}_1"]):
                    return SimpleNamespace(rowcount=0)
            setattr(row, state_name, params[state_name])
            setattr(row, f"{key}_error", params[f"{key}_error"])
            return SimpleNamespace(rowcount=1)
        if sql.startswith("SELECT alert_notifications."):
            assert "FOR UPDATE SKIP LOCKED" in sql
            is_pending = row.telegram_state == "queued" or row.bale_state == "queued"
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [row] if is_pending else []))
        assert sql.startswith("SELECT alert_engine_settings.settings")
        return SimpleNamespace(scalar_one_or_none=lambda: json.dumps(EngineSettings(
            notifications=NotificationPrefs(telegram_enabled=True, bale_enabled=True),
        ).to_dict()))


async def test_durable_claim_never_retries_interrupted_channel_but_allows_other_channel(monkeypatch):
    import pytest

    row = notification()
    store = ClaimStore(row)
    monkeypatch.setattr(settings, "telegram_bot_token", "telegram-test-secret")
    monkeypatch.setattr(settings, "bale_bot_token", "bale-test-secret")
    monkeypatch.setattr(notifier, "_chat_id_for", AsyncMock(return_value="telegram-chat"))
    monkeypatch.setattr(notifier, "_bale_chat_id_for", AsyncMock(return_value="bale-chat"))

    with pytest.raises(ProviderInterrupted):
        await notifier.drain_pending_durable(
            store.factory, now=NOW, sender_factory=store.sender_for("telegram", interrupt=True),
            bale_sender_factory=store.sender_for("bale"),
        )
    assert store.commits[-1] == {"telegram": "sending", "bale": "queued"}
    assert store.network == ["telegram"]

    result = await notifier.drain_pending_durable(
        store.factory, now=NOW + notifier.CLAIM_EXPIRY + timedelta(seconds=1),
        sender_factory=store.sender_for("telegram"), bale_sender_factory=store.sender_for("bale"),
    )
    assert result["telegram_expired_claims"] == result["bale_accepted"] == 1
    assert (row.telegram_state, row.bale_state) == ("uncertain", "accepted")
    assert row.telegram_attempts == row.bale_attempts == 1
    assert store.network == ["telegram", "bale"]


async def test_later_channel_does_not_receive_alert_that_expired_during_first_send(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(notifier, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    row = notification(severity="opportunity", valid_until=NOW + timedelta(seconds=2))
    session = Session([row], {
        ("same-user", None): NotificationPrefs(telegram_enabled=True, bale_enabled=True),
    })
    monkeypatch.setattr(settings, "telegram_bot_token", "fixture")
    monkeypatch.setattr(settings, "bale_bot_token", "fixture")
    monkeypatch.setattr(notifier, "_chat_id_for", AsyncMock(return_value="fixture"))
    monkeypatch.setattr(notifier, "_bale_chat_id_for", AsyncMock(return_value="fixture"))

    async def first_send(_):
        clock[0] = 3.0
        return SimpleNamespace(success=True)

    second_send = AsyncMock(return_value=SimpleNamespace(success=True))
    await notifier.deliver_pending(
        session, now=NOW, sender_factory=lambda *_: SimpleNamespace(send=first_send),
        bale_sender_factory=lambda *_: SimpleNamespace(send=second_send),
    )

    assert row.telegram_state == "accepted"
    assert row.bale_state == "suppressed_stale"
    assert row.bale_attempts == 0
    second_send.assert_not_awaited()


async def test_threshold_expiring_during_link_lookup_is_not_sent(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(notifier, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    row = notification(event_type="threshold_trigger", dedupe_key="threshold:test",
                       valid_until=NOW + timedelta(seconds=2))
    session = Session([row], {("same-user", None): NotificationPrefs(telegram_enabled=True)})
    monkeypatch.setattr(settings, "telegram_bot_token", "fixture")

    async def lookup(*_):
        clock[0] = 3.0
        return "fixture"

    monkeypatch.setattr(notifier, "_chat_id_for", lookup)
    send = AsyncMock(return_value=SimpleNamespace(success=True))
    await notifier.deliver_pending(
        session, now=NOW, sender_factory=lambda *_: SimpleNamespace(send=send),
    )

    assert row.telegram_state == "suppressed_stale"
    assert row.telegram_attempts == 0
    send.assert_not_awaited()

async def test_durable_drain_skips_transport_if_claim_commit_crosses_expiry(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(notifier, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(notifier, "_chat_id_for", AsyncMock(return_value="test-chat"))
    row = notification(severity="opportunity", valid_until=NOW + timedelta(seconds=1),
                       bale_state="not_requested")
    store = ClaimStore(row)
    commit = ClaimSession.commit

    async def delayed_commit(session):
        await commit(session)
        if row.telegram_state == "sending":
            clock[0] = 1.0

    monkeypatch.setattr(ClaimSession, "commit", delayed_commit)
    result = await notifier.drain_pending_durable(
        store.factory, now=NOW, sender_factory=store.sender_for("telegram"),
    )
    assert store.network == []
    assert row.telegram_state == "suppressed_stale"
    assert row.telegram_attempts == 1
    assert result["telegram_suppressed_stale"] == result["suppressed_stale"] == 1
    assert result["claim_conflict"] == 0


async def test_expired_durable_claim_does_not_overwrite_quarantine(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(notifier, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(settings, "telegram_bot_token", "test-token")
    monkeypatch.setattr(notifier, "_chat_id_for", AsyncMock(return_value="test-chat"))
    row = notification(severity="opportunity", valid_until=NOW + timedelta(seconds=1),
                       bale_state="not_requested")
    store = ClaimStore(row)
    commit = ClaimSession.commit

    async def delayed_commit(session):
        await commit(session)
        if row.telegram_state == "sending":
            clock[0] = 1.0
            row.telegram_state = "uncertain"
            row.telegram_error = "concurrent sweep"

    monkeypatch.setattr(ClaimSession, "commit", delayed_commit)
    result = await notifier.drain_pending_durable(
        store.factory, now=NOW, sender_factory=store.sender_for("telegram"),
    )
    assert store.network == []
    assert row.telegram_state == "uncertain"
    assert row.telegram_error == "concurrent sweep"
    assert result["claim_conflict"] == 1
    assert result["telegram_suppressed_stale"] == 0
