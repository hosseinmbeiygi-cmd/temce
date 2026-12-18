from __future__ import annotations

import pytest

from apps.api.endpoints.news import create_news
from core.result import Result
from domain.news.news_item import NewsItem
from schemas.api.news import NewsCreateRequest


class _FakeNewsService:
    def __init__(self) -> None:
        self.payload: dict[str, object] | None = None

    async def create(self, **payload: object) -> Result[NewsItem]:
        self.payload = payload
        return Result.ok(NewsItem(id="news-test", **payload))


@pytest.mark.asyncio
async def test_create_news_forwards_title_and_write_fields() -> None:
    service = _FakeNewsService()
    body = NewsCreateRequest(
        title="بازار امروز",
        summary="خلاصه",
        source="manual",
        category="market",
    )

    response = await create_news(body, service)  # type: ignore[arg-type]

    assert response.success is True
    assert service.payload is not None
    assert service.payload["title"] == "بازار امروز"
    assert service.payload["summary"] == "خلاصه"
    assert service.payload["category"] == "market"
