"""Local advanced Codal remains source-compatible, with real filing identity."""

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.dependencies import get_db_session
from apps.api.endpoints.codal import router


class _ArchiveSession:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls: list[tuple[str, dict]] = []

    async def execute(self, statement, params):
        self.calls.append((" ".join(str(statement).split()), params))
        return SimpleNamespace(scalar=lambda: len(self.rows), fetchall=lambda: self.rows)


async def _query(db, **params):
    app = FastAPI()
    app.include_router(router, prefix="/codal")
    app.dependency_overrides[get_db_session] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
        return await client.get("/codal/brsapi-search", params=params)


async def test_advanced_rows_preserve_legacy_contract_and_exact_identity():
    db = _ArchiveSession([
        ("ABC", "Issuer", "monthly_activity", None, "audited", "1405-09-15", "Report",
         "/Reports/Decision.aspx?LetterSerial=AA%3D", "00012345678901234567890", date(2026, 12, 6)),
    ])
    response = await _query(db, symbol=" ABC ", date_start=" ۱۴۰۵/۰۹/۱۵ ", date_end="2026-12-07", audited="true")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["count_announcement"] == 1
    assert data["count_page"] == 1
    assert "announcements" not in data
    row = data["announcement"][0]
    assert row["l18"] == "ABC"
    assert row["l30"] == "Issuer"
    assert row["title"] == "Report"
    assert row["code"] == "monthly_activity"
    assert row["date_publish"] == "1405-09-15"
    assert row["link_attachment"].startswith("/Reports/Decision.aspx?")
    assert row["id"] == "00012345678901234567890"
    assert row["gregorian_date"] == "2026-12-06"
    for sql, args in db.calls:
        assert "gregorian_date >= :date_start" in sql
        assert "gregorian_date <= :date_end" in sql
        assert "audit_status = 'audited'" in sql
        assert args["symbol"] == "ABC"
        assert args["date_start"] == date(2026, 12, 6)
        assert args["date_end"] == date(2026, 12, 7)
    assert "id DESC" in db.calls[-1][0]


@pytest.mark.parametrize("with_dates", [
    {"date_start": "۱۴۰۵-۱۳-۰۱"},
    {"date_start": "2026-12-08", "date_end": "2026-12-07"},
    {"date_start": "2026-02-30"},
])
async def test_invalid_dates_never_run_an_unfiltered_query(with_dates):
    db = _ArchiveSession()
    response = await _query(db, **with_dates)
    assert response.status_code == 200
    assert response.json()["success"] is False
    assert not db.calls


async def test_blank_filters_get_clean_empty_and_last_legacy_page_is_bounded():
    db = _ArchiveSession()
    result = await _query(db, symbol="   ", date_start="   ", date_end=" ", page=100, category="7")
    assert result.status_code == 200
    assert result.json()["data"] == {"count_announcement": 0, "count_page": 0, "announcement": []}
    assert db.calls[0][1] == {}
    assert db.calls[1][1] == {"limit": 20, "offset": 1980}
    assert (await _query(db, page=101)).status_code == 422

