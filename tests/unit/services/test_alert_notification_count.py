from unittest.mock import AsyncMock, MagicMock

import pytest

from services.alert_engine.engine import AlertEngine


@pytest.mark.asyncio
async def test_count_unacknowledged_is_server_wide_and_user_scoped():
    session = MagicMock()
    session.scalar = AsyncMock(return_value=41)

    result = await AlertEngine(session).count_unacknowledged("usr_demo")

    assert result == 41
    statement = session.scalar.await_args.args[0]
    sql = str(statement)
    assert "alert_notifications.user_id" in sql
    assert "alert_notifications.acknowledged_at IS NULL" in sql
