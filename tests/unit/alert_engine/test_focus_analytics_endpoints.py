"""Regression tests for alert-cohort analytics entry points."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.alert_hub.services.backtest import get_backtest_summary
from app.alert_hub.services.ml import get_ml_prediction
from apps.api.endpoints import backtests, ml
from apps.api.endpoints.backtest_requests import RunOnAllSymbolsRequest
from core.result import Result
from ml import daily_ohlcv
from product_platform.tenancy.context import TenantContext
from repositories.prediction_repository import PredictionRepository
from services.alert_engine import focus
from services.alert_engine.focus import FocusSymbol

_CONTEXT = TenantContext("tenant", "owner")
_FIRST = "37281199178613855"
_SECOND = "46348559193224090"


@pytest.mark.asyncio
async def test_focus_backtest_uses_exact_id_only_and_cuts_at_completed_day(monkeypatch):
    targets = [FocusSymbol("main", _FIRST, _FIRST, "stock"),
               FocusSymbol("other", _SECOND, _SECOND, "stock")]
    lookup = AsyncMock(return_value=targets)
    session = object()
    monkeypatch.setattr(focus, "focus_universe", lookup)
    monkeypatch.setattr(daily_ohlcv, "latest_completed_day", lambda: date(2026, 12, 6))
    monkeypatch.setattr(backtests, "_FOCUS_RUN_LIMIT", 1)
    service = SimpleNamespace(
        run_backtest=AsyncMock(return_value=Result.ok(SimpleNamespace(id="bt", status="completed"))),
        get_result=AsyncMock(return_value=Result.ok({"total_trades": 7})),
    )

    response = await backtests.run_backtest_on_all_symbols(
        RunOnAllSymbolsRequest(start_date="2025-01-01", end_date="2030-01-01"),
        service, session, _CONTEXT, True,
    )

    lookup.assert_awaited_once_with(session, user_id="owner", tenant_id="tenant")
    sent = service.run_backtest.await_args.kwargs
    assert sent["symbols"] == [_FIRST]
    assert sent["data_source"] == "offline_tsetmc"
    assert sent["end_date"] == date(2026, 12, 6)
    assert response.data["cohort_is_not_point_in_time"] is True
    assert response.data["deferred"] == 1
    assert response.data["results"][0]["symbol"] == "main"
    assert response.data["results"][0]["metrics"]["total_trades"] == 7


@pytest.mark.asyncio
async def test_focus_backtest_never_runs_default_symbols_without_verified_scope(monkeypatch):
    lookup = AsyncMock(return_value=[])
    monkeypatch.setattr(focus, "focus_universe", lookup)
    service = SimpleNamespace(run_backtest=AsyncMock())
    none = await backtests._run_alert_focus_backtests(
        RunOnAllSymbolsRequest(), service, object(), _CONTEXT,
    )
    inconsistent = await backtests._run_alert_focus_backtests(
        RunOnAllSymbolsRequest(symbols=["other"]), service, object(), _CONTEXT,
    )
    assert not none.success and not inconsistent.success
    service.run_backtest.assert_not_awaited()


@pytest.mark.asyncio
async def test_focus_ml_abstains_on_wrong_instrument_id_and_keeps_exact_string(monkeypatch):
    targets = [FocusSymbol("wrong", _FIRST, _FIRST, "stock"),
               FocusSymbol("verified", _SECOND, _SECOND, "stock")]
    lookup = AsyncMock(return_value=targets)
    monkeypatch.setattr(focus, "focus_universe", lookup)
    monkeypatch.setattr(ml, "InstrumentRepository", Mock(side_effect=AssertionError("Must not query whole market")))
    predict = AsyncMock(side_effect=[
        Result.ok({"evaluation": {"instrument_id": "37281199178613860"}, "prediction": 100}),
        Result.ok({"evaluation": {"instrument_id": _SECOND}, "prediction": 200, "as_of": "2026-12-05"}),
    ])
    monkeypatch.setattr(ml, "InferenceService", lambda **_: SimpleNamespace(predict_real=predict))
    monkeypatch.setattr(ml, "_prediction_results", {})
    monkeypatch.setattr(PredictionRepository, "save_batch", AsyncMock())
    session = SimpleNamespace(commit=AsyncMock())

    response = await ml.predict_all({}, session, {"sub": "owner"}, _CONTEXT, True)

    lookup.assert_awaited_once_with(session, user_id="owner", tenant_id="tenant")
    assert response.data["results"][0]["prediction"] is None
    assert response.data["results"][0]["ins_code"] == _FIRST
    assert response.data["results"][1]["prediction"] == 200
    assert response.data["results"][1]["ins_code"] == _SECOND
    assert response.data["successful"] == 1
    assert response.data["failed"] == 1


@pytest.mark.asyncio
async def test_legacy_assessment_never_presents_unverified_numbers_as_evidence():
    a = await get_ml_prediction("sym")
    b = await get_backtest_summary("sym")
    assert a["status"] == b["status"] == "unverified"
    assert a["confidence"] is None
    assert a["technicalHealthScore"] is None
    assert b["bestStrategy"] is None and b["winRate"] is None
