from __future__ import annotations

from types import SimpleNamespace

from core.result import Result


async def test_history_fetch_uses_shared_client_and_passes_provider_params(monkeypatch) -> None:
    import brsapi.services.history_fetch_service as module

    calls: list[tuple[object, dict[str, object]]] = []

    class FakeClient:
        def __init__(self, *, api_key: str) -> None:
            assert api_key == module.API_KEY

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

        async def fetch(self, endpoint, *, params=None, category_override=None):
            calls.append((endpoint, dict(params or {})))
            assert category_override is None
            return Result.ok(
                SimpleNamespace(
                    data={"history_daily": [{"date": "1404-01-01", "close": 1}]}
                )
            )

    monkeypatch.setattr(module, "BrsApiClient", FakeClient)

    rows = await module.HistoryFetchService().fetch_history(
        "XAUUSD", date_start="1403-01-01", date_end="1404-01-01"
    )

    assert rows == [{"date": "1404-01-01", "close": 1}]
    assert len(calls) == 1
    endpoint, params = calls[0]
    assert endpoint.path == "/Market/Gold_Currency_Pro.php"
    assert params == {
        "history": 2,
        "symbol": "XAUUSD",
        "date_start": "1403-01-01",
        "date_end": "1404-01-01",
    }
