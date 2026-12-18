"""Run sender entry points against deterministic fake HTTP responses only."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from integrations.notifications import bale_sender, telegram_sender


@pytest.mark.parametrize("module, sender", [
    (telegram_sender, telegram_sender.TelegramSender),
    (bale_sender, bale_sender.BaleSender),
])
@pytest.mark.parametrize("payload, expected, code", [
    ('{"ok":true,"result":{"message_id":1}}', True, None),
    ('{"ok":false,"error_code":400,"description":"not accepted"}', False, "delivery_rejected"),
    ('{"ok":false,"error_code":429}', False, "delivery_retryable"),
    ('{"ok":"true"}', False, "delivery_uncertain"),
    ('{"other":"unknown"}', False, "delivery_uncertain"),
    ("<html>proxy page</html>", False, "delivery_uncertain"),
])
async def test_bot_delivery_requires_explicit_boolean_acknowledgement(monkeypatch, module, sender, payload, expected, code):
    resp = httpx.Response(200, text=payload, request=httpx.Request("POST", "https://example.invalid/send"))
    client = AsyncMock()
    client.post.return_value = resp
    context = MagicMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: context)
    result = await sender(bot_token="test:os-not-real", chat_id="test-chat").send("notification")
    assert result.success is expected
    assert result.error_code == code
    assert client.post.await_count == 1
