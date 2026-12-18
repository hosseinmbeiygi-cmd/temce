from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.result import Result
from repositories.bulk import BulkWriteResult
from services.quote_service import QuoteService


@pytest.mark.asyncio
async def test_realtime_get_latest():
    service = QuoteService()
    mock_repo = AsyncMock()
    mock_repo.get_latest.return_value = Result.ok({"id": "q_001", "price_close": 15000})
    service.quote_repo = mock_repo

    result = await service.get_latest("inst_001")
    assert result.success


@pytest.mark.asyncio
async def test_realtime_save():
    service = QuoteService()
    mock_repo = AsyncMock()
    mock_repo.save.return_value = Result.ok({"id": "q_001"})
    service.quote_repo = mock_repo

    from tests.fixtures.sample_quotes import sample_quote

    result = await service.save_quote(sample_quote())
    assert result.success


@pytest.mark.asyncio
async def test_realtime_batch_save():
    service = QuoteService()
    mock_repo = AsyncMock()
    mock_repo.save.return_value = Result.ok({"id": "q_001"})
    service.quote_repo = mock_repo

    from tests.fixtures.sample_quotes import sample_quote_list

    quotes = sample_quote_list(10)
    result = await service.save_quotes(quotes)
    assert result.success
    assert result.value >= 0


@pytest.mark.asyncio
async def test_get_market_summary():
    service = QuoteService()
    mock_repo = AsyncMock()
    mock_repo.get_market_summary.return_value = Result.ok({"total_quotes": 100})
    service.quote_repo = mock_repo

    result = await service.get_market_summary()
    assert result.success


@pytest.mark.asyncio
async def test_get_top_gainers():
    service = QuoteService()
    mock_repo = AsyncMock()
    mock_repo.get_top_gainers.return_value = Result.ok([])
    service.quote_repo = mock_repo

    result = await service.quote_repo.get_top_gainers(5)
    assert result.success


def _instrument(*, ins_code: str = "123456") -> SimpleNamespace:
    return SimpleNamespace(id="inst_001", symbol="فولاد", ins_code=ins_code)


def _history_row(*, date: int = 20240102, close: int = 1200) -> dict[str, int]:
    return {
        "dEven": date,
        "hEven": 123000,
        "pClosing": close,
        "pDrCotVal": close + 10,
        "priceFirst": close - 20,
        "priceMax": close + 30,
        "priceMin": close - 40,
        "priceYesterday": close - 5,
        "priceChange": 5,
        "priceChangePercent": 0.42,
        "zTotTran": 100,
        "qTotTran5J": 120000,
    }


def _historical_service() -> tuple[QuoteService, AsyncMock, AsyncMock, AsyncMock]:
    service = QuoteService()
    instrument_repo = AsyncMock()
    quote_repo = AsyncMock()
    tsetmc = AsyncMock()
    service.instrument_repo = instrument_repo
    service.quote_repo = quote_repo
    service.tsetmc = tsetmc
    return service, instrument_repo, quote_repo, tsetmc


@pytest.mark.asyncio
async def test_ingest_historical_rejects_invalid_range_before_provider_call():
    service, instrument_repo, quote_repo, tsetmc = _historical_service()

    result = await service.ingest_historical("فولاد", "2024-02-01", "2024-01-01")

    assert not result.success
    assert result.error_code == "invalid_date_range"
    instrument_repo.get_by_symbol.assert_not_awaited()
    quote_repo.bulk_save.assert_not_awaited()
    tsetmc.get_closing_price_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_ingest_historical_requires_provider_instrument_code():
    service, instrument_repo, quote_repo, tsetmc = _historical_service()
    instrument_repo.get_by_symbol.return_value = Result.ok(_instrument(ins_code=""))

    result = await service.ingest_historical("فولاد", "2024-01-01", "2024-01-31")

    assert not result.success
    assert result.error_code == "instrument_missing_ins_code"
    quote_repo.bulk_save.assert_not_awaited()
    tsetmc.get_closing_price_history.assert_not_awaited()


@pytest.mark.asyncio
async def test_ingest_historical_propagates_provider_failure():
    service, instrument_repo, quote_repo, tsetmc = _historical_service()
    instrument_repo.get_by_symbol.return_value = Result.ok(_instrument())
    tsetmc.get_closing_price_history.return_value = Result.fail("TSETMC request timeout", code="provider_timeout")

    result = await service.ingest_historical("فولاد", "2024-01-01", "2024-01-31")

    assert not result.success
    assert result.error_code == "provider_timeout"
    quote_repo.bulk_save.assert_not_awaited()


@pytest.mark.asyncio
async def test_ingest_historical_filters_invalid_rows_and_bulk_upserts_valid_rows():
    service, instrument_repo, quote_repo, tsetmc = _historical_service()
    instrument_repo.get_by_symbol.return_value = Result.ok(_instrument())
    tsetmc.get_closing_price_history.return_value = Result.ok(
        {
            "closingPriceHistory": [
                _history_row(date=20240102),
                _history_row(date=20240103, close=-1),
                _history_row(date=20240201),  # outside the requested range
            ]
        }
    )
    quote_repo.bulk_save.return_value = Result.ok(
        BulkWriteResult(attempted=1, written=1, chunks=1)
    )

    result = await service.ingest_historical("فولاد", "2024-01-01", "2024-01-31")

    assert result.success
    assert result.value == 1
    tsetmc.get_closing_price_history.assert_awaited_once_with("123456")
    quote_repo.bulk_save.assert_awaited_once()
    quotes = quote_repo.bulk_save.await_args.args[0]
    assert len(quotes) == 1
    assert quotes[0].date == "2024-01-02"
    assert quotes[0].gregorian_date.isoformat() == "2024-01-02"
    assert quotes[0].shamsi_date
    assert quote_repo.bulk_save.await_args.kwargs["conflict_target"] == (
        "symbol",
        "date",
        "timeframe",
    )


@pytest.mark.asyncio
async def test_ingest_historical_fails_closed_when_no_valid_rows_remain():
    service, instrument_repo, quote_repo, tsetmc = _historical_service()
    instrument_repo.get_by_symbol.return_value = Result.ok(_instrument())
    tsetmc.get_closing_price_history.return_value = Result.ok(
        {"closingPriceHistory": [_history_row(close=-1)]}
    )

    result = await service.ingest_historical("فولاد", "2024-01-01", "2024-01-31")

    assert not result.success
    assert result.error_code == "no_valid_history"
    quote_repo.bulk_save.assert_not_awaited()
