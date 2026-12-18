from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tabdeal.client import TabdealClient


class _Response:
    def __init__(self, payload: object):
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self.payload


@pytest.mark.asyncio
async def test_delete_signs_with_configured_api_secret() -> None:
    client = TabdealClient(api_key="key", api_secret="secret")
    client._http = SimpleNamespace(
        delete=AsyncMock(return_value=_Response({"ok": True})),
    )

    result = await client._delete("/private", {"orderId": 7})

    assert result == {"ok": True}
    params = client._http.delete.await_args.kwargs["params"]
    assert params["signature"]
    assert params["timestamp"]


@pytest.mark.asyncio
async def test_listen_key_mutations_return_validated_json() -> None:
    response = _Response({"listenKey": "lk-1"})
    client = TabdealClient()
    client._http = SimpleNamespace(
        put=AsyncMock(return_value=response),
        delete=AsyncMock(return_value=response),
    )

    renewed = await client.renew_listen_key("lk-1")
    closed = await client.close_listen_key("lk-1")

    assert renewed == {"listenKey": "lk-1"}
    assert closed == {"listenKey": "lk-1"}
