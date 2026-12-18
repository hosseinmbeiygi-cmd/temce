"""Compatibility entrypoints must execute the real news ingestion pipeline."""

from __future__ import annotations

import pytest


def _fake_session_stream(session):
    async def _stream():
        yield session

    return _stream


class _FakeIngestionService:
    calls: list[dict] = []

    def __init__(self, session):
        self.session = session

    async def ingest(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "fetched": 3,
            "saved": 2,
            "errors": 0,
            "fetch_error": "",
            "duplicates_removed": 1,
            "filtered_out": 0,
        }


@pytest.mark.asyncio
async def test_news_flow_runs_real_ingestion(monkeypatch) -> None:
    import orchestration.news_flow as module

    _FakeIngestionService.calls = []
    monkeypatch.setattr(module, "get_session", _fake_session_stream(object()))
    monkeypatch.setattr(module, "NewsIngestionService", _FakeIngestionService)

    result = await module.NewsFlow().run(
        {"sources": ["rss"], "limit": 7, "skip_sentiment": True}
    )

    assert result.success is True
    assert result.value["saved"] == 2
    assert _FakeIngestionService.calls[0]["sources"] == ["rss"]
    assert _FakeIngestionService.calls[0]["limit_per_source"] == 7
    assert _FakeIngestionService.calls[0]["skip_sentiment"] is True


@pytest.mark.asyncio
async def test_news_sync_job_runs_real_ingestion(monkeypatch) -> None:
    import jobs.news_sync as module

    _FakeIngestionService.calls = []
    monkeypatch.setattr(module, "get_session", _fake_session_stream(object()))
    monkeypatch.setattr(module, "NewsIngestionService", _FakeIngestionService)

    result = await module.NewsSyncJob().execute(
        payload={"sources": ["rss"], "limit": 9}
    )

    assert result.success is True
    assert result.value["fetched"] == 3
    assert _FakeIngestionService.calls[0]["sources"] == ["rss"]
    assert _FakeIngestionService.calls[0]["limit_per_source"] == 9
