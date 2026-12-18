"""Security contract for the asynchronous news refresh status."""

from __future__ import annotations

import pytest

from apps.api.endpoints.news import _safe_refresh_error


def test_refresh_failure_status_does_not_expose_exception_details() -> None:
    secret = "postgresql://user:super-secret@example.test/temce"

    result = _safe_refresh_error(RuntimeError(f"connection failed: {secret}"))

    assert result == {
        "error_code": "refresh_failed",
        "error_type": "RuntimeError",
    }
    assert secret not in str(result)


@pytest.mark.asyncio
async def test_refresh_task_records_sanitized_failure(monkeypatch, caplog) -> None:
    from apps.api.endpoints import news as news_endpoint

    captured: list[object] = []
    original_status = news_endpoint._refresh_status.copy()

    def capture_task(coro, _name: str) -> None:
        captured.append(coro)

    def broken_session():
        raise RuntimeError("database password=super-secret")

    monkeypatch.setattr("apps.api.app._track_background_task", capture_task)
    monkeypatch.setattr("core.database.get_session", broken_session)
    news_endpoint._refresh_status.update(
        {"running": False, "last_run": None, "last_result": None}
    )
    try:
        response = await news_endpoint.refresh_news()
        assert response.data["status"] == "started"
        assert len(captured) == 1
        with caplog.at_level("ERROR"):
            await captured[0]
        assert news_endpoint._refresh_status["last_result"] == {
            "error_code": "refresh_failed",
            "error_type": "RuntimeError",
        }
        assert "super-secret" not in str(news_endpoint._refresh_status)
        assert "super-secret" not in caplog.text
    finally:
        news_endpoint._refresh_status.clear()
        news_endpoint._refresh_status.update(original_status)
