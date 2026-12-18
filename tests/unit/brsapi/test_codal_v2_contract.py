from unittest.mock import AsyncMock

import httpx
import pytest

from brsapi.client import BrsApiClient
from brsapi.config import BrsApiEndpoints
from brsapi.parsers.codal import CodalParser
from brsapi.parsers.errors import BrsApiParseError
from brsapi.rate_limiter import RateLimiter
from brsapi.services.sync_service import validate_codal_query


def envelope(*, status="success", total=1, page=1, data=None, account=None):
    return {
        "code_http": 200, "successful": True, "status": status,
        "count_announcement": total, "count_page": (total + 19) // 20,
        "page": page, "date_field": "date_send", "data": data or [],
        "account": account,
    }


def test_codals_empty_states_are_not_equivalent():
    empty = CodalParser.parse(envelope(status="no_data", total=0))
    outside = CodalParser.parse(envelope(total=21, page=3))
    assert empty["status"] == "no_data" and empty["count_page"] == 0
    assert outside["status"] == "success" and outside["count_page"] == 2
    assert outside["announcements"] == []
    with pytest.raises(BrsApiParseError):
        CodalParser.parse(envelope(total=21, page=2))


def test_codal_dates_and_optional_links_are_independent():
    row = {
        "tracing_no": "12345", "date_send": "1405-08-03", "date_publish": None,
        "link": "https://codal.ir/Reports/Decision.aspx?LetterSerial=abc",
        "link_pdf": "https://codal.ir/DownloadFile.aspx?hs=abc",
        "link_excel": None, "link_attachment": None,
    }
    result = CodalParser.parse(envelope(data=[row], account={
        "usage_today": 1, "usage_today_limit": 20, "key": "not-public",
    }))
    item = result["announcements"][0]
    assert item["date_send"] == "1405-08-03" and not item["date_publish"]
    assert item["link_pdf"] == row["link_pdf"] and not item["link_excel"]
    assert result["account"] == {"usage_today": 1, "usage_today_limit": 20}


@pytest.mark.parametrize("query", [
    {"date_start": "1405-07-31"}, {"date_end": "2026-12-09"}, {"page": True},
    {"page": 1.2}, {"date_field": "bad"},
    {"date_start": "1405-06-02", "date_end": "1405-06-01"},
])
def test_codal_bad_local_queries_do_not_spend_quota(query):
    with pytest.raises(ValueError):
        validate_codal_query(**query)


@pytest.mark.asyncio
async def test_codal_quota_stops_without_retry_and_reserves_for_every_wire(monkeypatch):
    monkeypatch.setattr("brsapi.client.asyncio.sleep", AsyncMock())
    governor = AsyncMock()
    client = BrsApiClient(api_key="offline-test", rate_limiter=RateLimiter(), budget_governor=governor)
    client._max_retries = 2
    endpoint = BrsApiEndpoints.CODAL_ANNOUNCEMENT
    counts = [0]
    def transport(request):
        counts[0] += 1
        assert governor.acquire.await_count == counts[0]
        assert request.url.path == endpoint.path
        if counts[0] == 1:
            return httpx.Response(500)
        return httpx.Response(429, json={"status": "rate_limit", "successful": False})
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http:
        client._client = http
        first = await client._do_fetch("https://api.brsapi.ir" + endpoint.path, {}, "codal", endpoint)
        second = await client._do_fetch("https://api.brsapi.ir" + endpoint.path, {}, "codal", endpoint)
    assert first.error_code == second.error_code == "quota_exhausted"
    assert counts[0] == governor.acquire.await_count == 2


@pytest.mark.asyncio
async def test_codal_lower_provider_daily_limit_is_respected():
    governor = AsyncMock()
    client = BrsApiClient(api_key="offline-test", rate_limiter=RateLimiter(), budget_governor=governor)
    endpoint = BrsApiEndpoints.CODAL_ANNOUNCEMENT
    response = envelope(status="no_data", total=0, account={"usage_today": 20, "usage_today_limit": 20})
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response))) as http:
        client._client = http
        first = await client._do_fetch("https://api.brsapi.ir" + endpoint.path, {}, "codal", endpoint)
        second = await client._do_fetch("https://api.brsapi.ir" + endpoint.path, {}, "codal", endpoint)
    assert first.success
    assert second.error_code == "quota_exhausted"
    assert governor.acquire.await_count == 1


@pytest.mark.asyncio
async def test_codal_provider_search_http_route_sends_combined_filters(monkeypatch):
    from fastapi import FastAPI

    from apps.api.endpoints import brsapi
    from brsapi.client import BrsApiResponse
    from core.result import Result

    fetch = AsyncMock(return_value=Result.ok(BrsApiResponse(
        endpoint="/Codal/v2/Announcement.php", status_code=200,
        data={**envelope(total=21, page=3), "date_field": "date_title"},
    )))
    monkeypatch.setattr("brsapi.client.get_client", AsyncMock(return_value=type("Client", (), {"fetch": fetch})()))
    app = FastAPI()
    app.include_router(brsapi.router)
    app.dependency_overrides[brsapi.get_db_session] = lambda: object()
    params = {
        "l18": "example", "l30": "issuer", "title": "report", "date_start": "1405-08-01",
        "date_end": "1405-08-30", "date_field": "date_title", "page": 3,
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        response = await http.get("/codal-announcements/provider-search", params=params)
        assert response.status_code == 200
        result = response.json()
        assert result["success"] and result["data"]["out_of_range"]
        assert result["data"]["count_announcement"] == 21
        assert fetch.await_args.kwargs["params"] == {k: str(v) for k, v in params.items()}
        response = await http.get("/codal-announcements/provider-search", params={"date_start": "2026-01-01"})
        assert response.json()["error"]["code"] == "invalid_param"
        assert fetch.await_count == 1


@pytest.mark.asyncio
async def test_codal_in_band_errors_keep_details_without_exposing_key():
    governor = AsyncMock()
    key = "offline+secret"
    client = BrsApiClient(api_key=key, rate_limiter=RateLimiter(), budget_governor=governor)
    endpoint = BrsApiEndpoints.CODAL_ANNOUNCEMENT
    body = {"status": "missing_param", "code_http": 400, "successful": False,
            "message_error": "Missing filter; offline+secret / offline%2Bsecret"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))) as http:
        client._client = http
        result = await client._do_fetch("https://api.brsapi.ir" + endpoint.path, {}, "codal", endpoint)
    assert result.error_code == "invalid_param"
    assert "Missing filter" in result.error
    assert key not in result.error and "offline%2Bsecret" not in result.error
    assert governor.acquire.await_count == 1
