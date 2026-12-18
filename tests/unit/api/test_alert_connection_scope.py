from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from apps.api.endpoints import alert_monitors
from services.alert_engine import notifier


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["telegram", "bale"])
async def test_manual_connection_check_dispatches_and_reads_only_exact_test(monkeypatch, channel):
    session = MagicMock()
    row = MagicMock()
    session.scalar = AsyncMock(return_value=row)
    dispatch = AsyncMock()
    monkeypatch.setattr(notifier, "deliver_pending", dispatch)
    payload = {"id": "test-notification", channel: {"state": "accepted"}}
    to_dict = MagicMock(return_value=payload)
    monkeypatch.setattr(notifier, "to_dict", to_dict)
    now = datetime.now(UTC)

    result = await alert_monitors._deliver_test_notification(
        session, user_id="owner", tenant_id="tenant", notification_id="test-notification", channel=channel, now=now
    )

    assert result == payload
    dispatch.assert_awaited_once_with(
        session, now=now, user_id="owner", tenant_id="tenant",
        notification_id="test-notification", channel=channel, max_attempts=1
    )
    query = session.scalar.await_args.args[0]
    assert set(query.compile().params.values()) == {"test-notification", "owner", "tenant"}
    to_dict.assert_called_once_with(row)


@pytest.mark.asyncio
async def test_manual_connection_check_never_dispatches_if_creation_returns_no_id(monkeypatch):
    session = MagicMock()
    session.scalar = AsyncMock()
    dispatch = AsyncMock()
    monkeypatch.setattr(notifier, "deliver_pending", dispatch)

    assert await alert_monitors._deliver_test_notification(
        session, user_id="owner", tenant_id="tenant", notification_id=None, channel="bale", now=datetime.now(UTC)
    ) is None

    dispatch.assert_not_awaited()
    session.scalar.assert_not_awaited()
