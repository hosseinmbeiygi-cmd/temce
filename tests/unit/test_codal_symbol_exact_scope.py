from datetime import date
from unittest.mock import AsyncMock, Mock

import pytest

import services.codal_symbol_analysis as analysis

DAY = date(2026, 12, 6)


def _filing(serial: str, trace: int, *, day: str = "1405/09/15") -> dict:
    return {
        "Symbol": "ABC",
        "CompanyName": "Exact issuer",
        "Title": "A filing",
        "PublishDateTime": f"{day} 10:00",
        "Url": f"/Reports/Decision.aspx?LetterSerial={serial}",
        "TracingNo": trace,
    }


@pytest.mark.parametrize("limit", [1, 20])
async def test_exact_instrument_never_uses_symbol_only_archive(monkeypatch, limit):
    archive = Mock(return_value=[_filing("WrongArchive", 53)])
    stored = AsyncMock(return_value=[
        _filing("ExactStored", 52),
        _filing("FutureExact", 54, day="1405/09/16"),
    ])
    monkeypatch.setattr(analysis, "_read_archive", archive)
    monkeypatch.setattr(analysis, "_read_existing_notices", stored)

    result = await analysis.official_codal_symbol_analysis(
        "ABC", as_of=DAY, limit=limit, ins_code="1234",
    )

    assert [item["official_letter_serial"] for item in result["filings"]] == ["ExactStored"]
    assert result["as_of"] == "2026-12-06"
    assert result["matched_count"] == 1
    stored.assert_awaited_once_with("ABC", DAY, limit + 20, "1234")
    archive.assert_not_called()


async def test_unverified_network_cannot_fill_exact_instrument(monkeypatch):
    monkeypatch.setattr(analysis, "_read_archive", Mock(return_value=[]))
    monkeypatch.setattr(analysis, "_read_existing_notices", AsyncMock(return_value=[]))
    client = Mock()
    client.stream.side_effect = AssertionError("Symbol search cannot verify instrument identity")

    result = await analysis.official_codal_symbol_analysis(
        "ABC", as_of=DAY, ins_code="1234", client=client, allow_official_network=True,
    )

    assert result["status"] == "no_verified_filings"
    assert result["filings"] == []
    assert result["refresh_state"] == "exact_instrument_requires_local_match"
    client.stream.assert_not_called()


async def test_symbol_only_retains_observed_archive(monkeypatch):
    archive = Mock(return_value=[_filing("SymbolArchive", 53)])
    monkeypatch.setattr(analysis, "_read_archive", archive)
    stored = AsyncMock()
    monkeypatch.setattr(analysis, "_read_existing_notices", stored)

    result = await analysis.official_codal_symbol_analysis("ABC", as_of=DAY, limit=1)

    assert result["source"] == "official_local_archive"
    assert [item["official_letter_serial"] for item in result["filings"]] == ["SymbolArchive"]
    stored.assert_not_awaited()


@pytest.mark.parametrize("source_date", ["2026-12-06 10:00", "2026/12/06 10:00", "2026-12-06T10:00:00"])
async def test_exact_instrument_uses_valid_gregorian_publication_dates(monkeypatch, source_date):
    current = dict(_filing("ExactGregorian", 52), PublishDateTime=source_date)
    invalid = dict(_filing("InvalidPrefix", 53), PublishDateTime="not a date 1405/09/15 10:00")
    future = dict(_filing("FutureGregorian", 54), PublishDateTime="2026-12-07 10:00")
    monkeypatch.setattr(
        analysis, "_read_existing_notices", AsyncMock(return_value=[current, invalid, future]),
    )

    result = await analysis.official_codal_symbol_analysis(
        "ABC", as_of=DAY, ins_code="1234",
    )

    assert [(item["filing_key"], item["published_on"], item["published_at_source"])
            for item in result["filings"]] == [
        ("serial:ExactGregorian", "2026-12-06", source_date),
    ]
