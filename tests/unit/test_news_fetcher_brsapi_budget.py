from __future__ import annotations

from types import SimpleNamespace

from core.result import Result


def test_brsapi_news_uses_the_central_budgeted_client(monkeypatch) -> None:
    from services.chat import news_fetcher

    calls: list[tuple[object, dict[str, str]]] = []

    class FakeClient:
        def __init__(self, *, api_key: str) -> None:
            assert api_key == "test-key"

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

        async def fetch(self, endpoint, *, params=None, category_override=None):
            calls.append((endpoint, dict(params or {})))
            assert category_override is None
            return Result.ok(
                SimpleNamespace(
                    status_code=200,
                    data=[
                        {
                            "title": "خبر بازار",
                            "body": "خلاصه",
                            "link": "https://example.test/news/1",
                            "date": "1404-01-01",
                        }
                    ],
                )
            )

    monkeypatch.setattr(news_fetcher, "BrsApiClient", FakeClient)
    fetcher = news_fetcher.NewsFetcher(brsapi_key="test-key")

    rows = fetcher._fetch_from_brsapi("فملی", 3)

    assert rows == [
        {
            "title": "خبر بازار",
            "summary": "خلاصه",
            "link": "https://example.test/news/1",
            "source": "BrsApi",
            "published": "1404-01-01",
            "symbol": "فملی",
        }
    ]
    assert len(calls) == 1
    endpoint, params = calls[0]
    assert endpoint.path == "/Market/News.php"
    assert params == {"l18": "فملی", "days": "3"}


def test_brsapi_news_provider_block_is_fail_closed(monkeypatch) -> None:
    from services.chat import news_fetcher

    class FakeClient:
        def __init__(self, *, api_key: str) -> None:
            return None

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

        async def fetch(self, endpoint, *, params=None, category_override=None):
            return Result.fail("provider blocked", code="provider_blocked")

    monkeypatch.setattr(news_fetcher, "BrsApiClient", FakeClient)
    fetcher = news_fetcher.NewsFetcher(brsapi_key="test-key")

    assert fetcher._fetch_from_brsapi("فملی", 1) == []
