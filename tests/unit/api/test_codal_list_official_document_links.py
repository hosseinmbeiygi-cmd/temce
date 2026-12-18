from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.dependencies import get_db_session
from apps.api.endpoints.codal import _to_report_response, router

_OFFICIAL_RELATIVE = "/Reports/Decision.aspx?LetterSerial=ExampleAA"
_OFFICIAL_ABSOLUTE = "https://codal.ir" + _OFFICIAL_RELATIVE
_NON_OFFICIAL = "https://example.invalid/Reports/Decision.aspx?LetterSerial=ExampleAA"
_NOT_DOCUMENT = "https://codal.ir/Unrelated.aspx?LetterSerial=ExampleAA"


@pytest.mark.parametrize("url", [_NON_OFFICIAL, _NOT_DOCUMENT, "not a filing link"])
def test_list_serialization_hides_unverified_filing_link(url):
    report = {"id": "stable-001", "attachment_url": url}
    result = _to_report_response(report)
    assert result.id == "stable-001"
    assert result.attachment_url == ""


def test_domain_listing_preserves_exact_official_link_and_id():
    report = SimpleNamespace(id="00017", attachment_url=_OFFICIAL_ABSOLUTE)
    result = _to_report_response(report)
    assert (result.id, result.attachment_url) == ("00017", _OFFICIAL_ABSOLUTE)


async def test_advanced_api_filters_link_without_hiding_row_or_rewriting_valid_relative():
    rows = [
        ("ABC", "Issuer", "", "", "", "1405-09-15", "Earlier", _OFFICIAL_RELATIVE, "00017", date(2026, 12, 6)),
        ("ABC", "Issuer", "", "", "", "1405-09-16", "Later", _NON_OFFICIAL, "18", date(2026, 12, 7)),
    ]

    class ReadOnlyArchive:
        async def execute(self, statement, params):
            assert str(statement).lstrip().startswith("SELECT")
            return SimpleNamespace(scalar=lambda: len(rows), fetchall=lambda: rows)

    app = FastAPI()
    app.include_router(router, prefix="/codal")
    app.dependency_overrides[get_db_session] = ReadOnlyArchive
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
        response = await client.get("/codal/brsapi-search")
    assert response.status_code == 200
    filings = response.json()["data"]["announcement"]
    assert [(r["id"], r["link"], r["link_attachment"]) for r in filings] == [
        ("00017", _OFFICIAL_RELATIVE, _OFFICIAL_RELATIVE),
        ("18", "", ""),
    ]
