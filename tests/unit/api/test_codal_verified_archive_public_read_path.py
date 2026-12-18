"""Isolated real-router check; simulated archive is not a public listing source."""

from datetime import date
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.dependencies import get_codal_service, get_db_session
from apps.api.endpoints.codal import router
from repositories.codal_repository import CodalRepository
from services.codal_import_receipt import bind_inserted_rows
from services.codal_projection_plan import CanonicalFiling
from services.codal_service import CodalService
from services.codal_verified_projection_preview import preview_verified_projection


def _link(serial):
    return f"https://codal.ir/Reports/Decision.aspx?LetterSerial={serial}"


def _report(id_, title, serial, source, day):
    return SimpleNamespace(
        id=id_, symbol="AAA", instrument_id="1234", company_name="Example issuer", summary=title,
        publish_date=day, report_type="financial_statements", fiscal_year="", period="",
        audit_status="audited", attachment_url=_link(serial), data_source=source,
    )


class _ReadOnlySession:
    def __init__(self, canonical, legacy):
        self.canonical = {row.id: row for row in canonical}
        self.legacy = {row.id: row for row in legacy}
        self.reads = []

    async def execute(self, statement):
        sql = " ".join(str(statement).split())
        params = statement.compile().params
        assert sql.startswith("SELECT ")
        if "FROM codal_reports" in sql:
            if "WHERE codal_reports.id =" in sql:
                id_ = next(iter(params.values()))
                self.reads.append(("local_id", id_))
                return SimpleNamespace(scalar_one_or_none=lambda: self.canonical.get(id_))
            assert "WHERE codal_reports.symbol =" in sql
            symbol = next(value for name, value in params.items() if name.startswith("symbol_"))
            rows = [row for row in self.canonical.values() if row.symbol == symbol]
            rows.sort(key=lambda row: row.publish_date, reverse=True)
            if "count(" in sql.lower():
                return SimpleNamespace(scalar=lambda: len(rows))
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))
        if "FROM brsapi_codal_announcements" in sql:
            assert "WHERE brsapi_codal_announcements.id =" in sql
            id_ = next(iter(params.values()))
            self.reads.append(("legacy_id", id_))
            return SimpleNamespace(scalar_one_or_none=lambda: self.legacy.get(id_))
        raise AssertionError(f"Unexpected fixture read: {sql}")


async def test_verified_preview_preserves_existing_link_and_never_promotes_unverified_or_absent():
    day = date(2026, 12, 6)
    # Both origins may be persisted as 'brsapi' by the current bridge. Neither a portal URL
    # nor this label identifies the validated import; only the out-of-band receipt does.
    official, correction, collision = (
        _report("00017", "Previously published filing", "ExactAA", "brsapi", "2026-12-06"),
        _report("42", "Newest provider correction", "ExactBB", "brsapi", "2026-12-07"),
        _report("public-conflict", "Conflicting candidate", "ExactCC", "brsapi", "2026-12-05"),
    )
    legacy = SimpleNamespace(id=42)  # auto's collision branch must not serialize either row
    db = _ReadOnlySession([official, correction, collision], [legacy])
    receipts = bind_inserted_rows(
        [
            {"tracing_no": track, "instrument_id": "1234", "gregorian_date": day,
             "content_hash": digest * 64, "serial": serial}
            for serial, track, digest in [
                ("ExactAA", "Track4", "a"), ("ExactCC", "Track8", "b"), ("ExactDD", "Track9", "c"),
            ]
        ],
        [(17, "Track4", "1234", day, "a" * 64), (18, "Track8", "1234", day, "b" * 64),
         (19, "Track9", "1234", day, "c" * 64)],
    )
    # Explicit synthetic candidate index, NOT backed by either public route or a DB query.
    candidates = [
        CanonicalFiling(official.id, "ExactAA", "1234", "Track4"),
        CanonicalFiling(correction.id, "ExactBB", "1234", "Track8"),
        CanonicalFiling(collision.id, "ExactCC", "1234", "Track8"),
    ]
    preview = preview_verified_projection(
        [17, 18, 19, 20], receipts,
        lambda serial, track: [row for row in candidates if row.serial == serial or row.tracking == track],
    )
    assert [(row.archive_id, row.status, row.canonical_id) for row in preview] == [
        (17, "matched", "00017"), (18, "conflict", None), (19, "unmatched", None),
        (20, "absent_receipt", None),
    ]
    app = FastAPI()
    app.include_router(router, prefix="/codal")
    app.dependency_overrides[get_codal_service] = lambda: CodalService(repo=CodalRepository(session=db))
    app.dependency_overrides[get_db_session] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client:
        listing = await client.get("/codal", params={"symbol": "AAA"})
        assert listing.status_code == 200
        assert listing.json()["success"]
        items = listing.json()["data"]["items"]
        assert [row["id"] for row in items] == ["42", "00017", "public-conflict"]
        assert items[1]["attachment_url"] == _link("ExactAA")
        assert items[0]["attachment_url"] == _link("ExactBB")
        # Current public contract has no verified-origin field. Archive-only receipt is not visible.
        assert all("provenance" not in row and "data_source" not in row for row in items)
        assert "ExactDD" not in listing.text and "Track4" not in listing.text
        detail = await client.get("/codal/filings/detail", params={"id": preview[0].canonical_id, "source": "local"})
        assert detail.status_code == 200
        data = detail.json()["data"]
        assert (data["id"], data["title"], data["link_attachment"]) == (
            "00017", "Previously published filing", _link("ExactAA"),
        )
        assert "Track4" not in detail.text and "Newest provider correction" not in detail.text
        for id_, status in [("AAA", 404), ("19", 404), ("42", 409)]:
            unresolved = await client.get("/codal/filings/detail", params={"id": id_})
            assert unresolved.status_code == status
            assert unresolved.json().get("data") is None
        assert db.reads == [
            ("local_id", "00017"), ("local_id", "AAA"), ("local_id", "19"), ("legacy_id", 19),
            ("local_id", "42"), ("legacy_id", 42),
        ]
