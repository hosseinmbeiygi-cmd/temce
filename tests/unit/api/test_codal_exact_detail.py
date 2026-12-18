"""Codal detail must use exact namespaced identity, never list position or ticker."""

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.dependencies import get_db_session
from apps.api.endpoints.codal import router


def _local(filing_id):
    return SimpleNamespace(
        id=filing_id, symbol="AAA", company_name="Local issuer", summary="Requested filing",
        report_type="financial_statements", publish_date="1405-09-15", audit_status="audited",
        attachment_url="/Reports/Decision.aspx?LetterSerial=REAL%3D",
    )


def _legacy(filing_id):
    return SimpleNamespace(
        id=filing_id, symbol="ZZZ", company_name="Legacy issuer", title="Requested legacy filing",
        code="ن-۱۰", gregorian_date=date(2026, 12, 6), date_publish="1405-09-15",
        time_publish="10:02", audit_status="unaudited", link="/Reports/Decision.aspx?LetterSerial=OLDER%3D",
        link_pdf="", link_excel="", link_attachment="",
    )


class _ExactOnlySession:
    def __init__(self, *, local=None, legacy=None):
        self.calls: list[tuple[str, object]] = []
        self.local = local or {}
        self.legacy = legacy or {}

    async def execute(self, statement):
        rendered = " ".join(str(statement).split())
        params = statement.compile().params
        assert len(params) == 1
        target = next(iter(params.values()))
        if "FROM codal_reports" in rendered:
            assert "WHERE codal_reports.id =" in rendered
            self.calls.append(("local", target))
            return SimpleNamespace(scalar_one_or_none=lambda: self.local.get(target))
        if "FROM brsapi_codal_announcements" in rendered:
            assert "WHERE brsapi_codal_announcements.id =" in rendered
            self.calls.append(("legacy", target))
            return SimpleNamespace(scalar_one_or_none=lambda: self.legacy.get(target))
        if "FROM brsapi_codal_attachments" in rendered:
            self.calls.append(("attachments", target))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))
        raise AssertionError(f"Unexpected scoped query: {rendered}")


async def _get(db, path="/codal/filings/detail", **params):
    app = FastAPI()
    app.include_router(router, prefix="/codal")
    app.dependency_overrides[get_db_session] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
        return await client.get(path, params=params)


@pytest.mark.parametrize("filing_id", [
    "0273e87a-cdb5-42be-91e0-e1d45a9db134",
    "00012345678901234567890",
    "filing? A%/#آ",
])
async def test_reads_only_requested_text_pk_after_url_decoding(filing_id):
    db = _ExactOnlySession(local={filing_id: _local(filing_id), "other": _local("other")})
    response = await _get(db, id=filing_id, source="local")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["id"] == filing_id
    assert data["source"] == "local"
    assert data["title"] == "Requested filing"
    assert data["date_publish"] == "2026-12-06"
    assert data["audit_status"] == "audited"
    assert not data["code"]  # category is not an official filing code
    assert data["link_attachment"] == "https://codal.ir/Reports/Decision.aspx?LetterSerial=REAL%3D"
    assert db.calls == [("local", filing_id)]


async def test_bare_exact_legacy_id_and_numeric_cross_source_conflict():
    record = _legacy(42)
    record.link_pdf = "https://codal.ir.invalid/Reports/Decision.aspx?LetterSerial=BAD"
    record.raw_json = "private portal marker"
    legacy_only = _ExactOnlySession(legacy={42: record})
    result = await _get(legacy_only, id="42")
    assert result.status_code == 200
    assert result.json()["data"]["id"] == "42"
    assert result.json()["data"]["source"] == "legacy"
    assert result.json()["data"]["link_pdf"] == ""
    assert "private portal marker" not in result.text
    assert legacy_only.calls == [("local", "42"), ("legacy", 42)]

    collision = _ExactOnlySession(local={"42": _local("42")}, legacy={42: _legacy(42)})
    ambiguous = await _get(collision, id="42")
    assert ambiguous.status_code == 409
    assert "data" not in ambiguous.json() or ambiguous.json()["data"] is None
    explicit = await _get(collision, id="42", source="local")
    assert explicit.status_code == 200
    assert explicit.json()["data"]["source"] == "local"


@pytest.mark.parametrize("absent", ["00042", "اوراق", "abc-not-in-archive"])
async def test_absent_id_never_guesses_symbol_or_numeric_prefix(absent):
    db = _ExactOnlySession(legacy={42: _legacy(42)})
    assert (await _get(db, id=absent)).status_code == 404
    assert db.calls == [("local", absent)]


@pytest.mark.parametrize("invalid", ["0", "000", " id "])
async def test_fake_or_non_exact_identifiers_do_not_query_tables(invalid):
    db = _ExactOnlySession()
    assert (await _get(db, id=invalid)).status_code == 422
    assert not db.calls


async def test_existing_symbol_and_attachment_routes_are_not_shadowed():
    db = _ExactOnlySession()
    insider = await _get(db, "/codal/AAA/insider")
    assert insider.status_code == 200
    assert insider.json()["data"]["symbol"] == "AAA"
    attachment = await _get(db, "/codal/announcements/42/attachments")
    assert attachment.status_code == 200
    assert attachment.json()["data"] == []
    assert db.calls == [("attachments", 42)]

async def test_legacy_overflow_is_not_queried_or_coerced():
    db = _ExactOnlySession()
    too_large = "9223372036854775808"
    assert (await _get(db, id=too_large, source="legacy")).status_code == 422
    assert not db.calls
    assert (await _get(db, id=too_large)).status_code == 404
    assert db.calls == [("local", too_large)]


async def test_outage_is_distinct_from_not_found_and_sanitized():
    class _Unavailable(_ExactOnlySession):
        async def execute(self, _):
            raise RuntimeError("internal fixture database address")

    response = await _get(_Unavailable(), id="exact", source="local")
    assert response.status_code == 503
    assert "internal fixture" not in response.text

