from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from services.codal_attachment_service import CodalAttachmentDownloadService as Service
from services.codal_symbol_analysis import normalize_filings, official_codal_symbol_analysis, official_url

DAY=date(2026,12,6)

def filing(**kw):
    d={"Symbol": "\u0645\u062f\u06cc\u0631", "CompanyName": "Fund A", "Title": "\u0635\u0648\u0631\u062a\u200c\u0647\u0627\u06cc \u0645\u0627\u0644\u06cc \u06f9 \u0645\u0627\u0647\u0647 (\u062d\u0633\u0627\u0628\u0631\u0633\u06cc \u0646\u0634\u062f\u0647)",
       "PublishDateTime": "1405/09/15 10:00", "Url": "/Reports/Decision.aspx?LetterSerial=abcde123", "TracingNo": 50}
    return {**d, **kw}

def test_point_in_time_and_unverified_numbers():
    r=normalize_filings([filing(),filing(TracingNo=51,PublishDateTime="1405/09/16 10:00")],"\u0645\u062f\u064a\u0631",as_of=DAY)
    f=r["filings"][0]
    assert len(r["filings"])==1 and f["audit_status"]=="unaudited" and f["period_months"]==9
    assert r["financial_metrics"]["status"]=="not_verified"
    assert official_url("//bad.domain/codal.ir") is None

def test_missing_tracing_uses_real_letter_serial_and_does_not_invent_number():
    r=normalize_filings([filing(TracingNo=None)],"\u0645\u062f\u06cc\u0631",as_of=DAY)
    assert r["filings"][0]["filing_key"]=="serial:abcde123"
    assert r["filings"][0]["tracing_no"] is None

def test_ambiguous_issuer_is_not_combined():
    r=normalize_filings([filing(),filing(CompanyName="Fund B",TracingNo=52,Url="/Reports/Decision.aspx?LetterSerial=abcdxyz1")],
                        "\u0645\u062f\u06cc\u0631",as_of=DAY)
    assert r["status"]=="ambiguous_issuer" and not r["filings"]

def test_attachment_key_content_addresses_revisions_and_different_announcements():
    service=Service(MagicMock())
    subject={"symbol": "SYM", "code": "N-10", "attachment_type": "excel"}
    a=SimpleNamespace(announcement_id=12,**subject)
    b=SimpleNamespace(announcement_id=13,**subject)
    key1=service._make_key(a,"application/ms-excel",b"<html>file-a</html>")
    key2=service._make_key(b,"application/ms-excel",b"<html>file-a</html>")
    key3=service._make_key(a,"application/ms-excel",b"<html>file-b</html>")
    assert len({key1,key2,key3})==3 and key1.endswith(".html")
    assert Service._normalize_url("/DownloadFile.aspx?hs=test")=="https://codal.ir/DownloadFile.aspx?hs=test"

@pytest.mark.asyncio
async def test_default_symbol_report_uses_stored_sources_only(monkeypatch):
    import services.codal_symbol_analysis as s
    monkeypatch.setattr(s,"_read_archive",lambda *_:[])
    monkeypatch.setattr(s,"_read_existing_notices",AsyncMock(return_value=[filing()]))
    r=await official_codal_symbol_analysis("\u0645\u062f\u06cc\u0631",as_of=DAY)
    assert r["refresh_state"]=="network_not_requested" and r["matched_count"]==1


@pytest.mark.parametrize("malformed", [17, ["incomplete import"], "https://["])
def test_invalid_optional_link_does_not_hide_verified_filing(malformed):
    row = filing(PdfUrl=malformed, ExcelUrl=malformed)
    result = normalize_filings([row], row["Symbol"], as_of=DAY)

    assert result["matched_count"] == 1
    assert result["latest"]["pdf_url"] is None
    assert result["latest"]["excel_url"] is None


@pytest.mark.asyncio
async def test_malformed_archived_report_link_does_not_break_stored_analysis(monkeypatch):
    import services.codal_symbol_analysis as service

    good = filing()
    bad = filing(Url=17, TracingNo=51)
    fallback = filing(
        Url="https://[",
        AttachmentUrl="/Reports/Decision.aspx?LetterSerial=abcde456",
        TracingNo=52,
    )
    monkeypatch.setattr(service, "_read_archive", lambda *_: [])
    monkeypatch.setattr(
        service, "_read_existing_notices", AsyncMock(return_value=[good, bad, fallback])
    )

    result = await official_codal_symbol_analysis(good["Symbol"], as_of=DAY)

    assert result["refresh_state"] == "network_not_requested"
    assert {row["tracing_no"] for row in result["filings"]} == {50, 52}


@pytest.mark.parametrize(
    "older,newer",
    [
        ("2026-12-06T08:00:00", "1405/09/15 10:00:00"),
        ("1405/09/15 08:00:00", "1405-09-15 09:00:00"),
        ("2026-12-06T99:00:00", "2026-12-06T09:00:00"),
    ],
)
def test_latest_same_day_uses_real_publication_time(older, newer):
    a = filing(PublishDateTime=older, TracingNo=60)
    b = filing(
        PublishDateTime=newer,
        TracingNo=59,
        Url="/Reports/Decision.aspx?LetterSerial=abcde456",
    )

    result = normalize_filings([a, b], a["Symbol"], as_of=DAY, limit=1)

    assert result["matched_count"] == 2
    assert result["latest"]["tracing_no"] == 59
    assert result["latest"]["published_at_source"] == newer
    assert result["filings"] == [result["latest"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed", ["{broken", b"\xff"])
async def test_actual_archive_keeps_valid_sibling_when_one_payload_is_corrupt(tmp_path, monkeypatch, malformed):
    import json
    import sqlite3

    import services.codal_symbol_analysis as service

    archive = tmp_path / "notice_fixture.sqlite"
    good = filing(Symbol="ABC")
    with sqlite3.connect(archive) as db:
        db.execute("CREATE TABLE disclosures(symbol TEXT, published_gregorian TEXT, tracing_no INTEGER, raw_json TEXT)")
        db.executemany(
            "INSERT INTO disclosures VALUES (?,?,?,?)",
            [("ABC", DAY.isoformat(), 51, malformed),
             ("ABC", DAY.isoformat(), 50, json.dumps(good))],
        )
    monkeypatch.setattr(service, "ARCHIVE", archive)
    stored = AsyncMock(return_value=[])
    monkeypatch.setattr(service, "_read_existing_notices", stored)

    result = await official_codal_symbol_analysis("ABC", as_of=DAY, limit=1)

    assert result["source"] == "official_local_archive"
    assert [row["tracing_no"] for row in result["filings"]] == [50]
    stored.assert_not_awaited()

