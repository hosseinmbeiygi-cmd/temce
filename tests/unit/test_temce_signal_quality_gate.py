
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.endpoints import multi_market_signals as endpoint
from ml.types import PredictionResult
from services.ml_signal_connector import MLSignalConnector


@pytest.mark.asyncio
async def test_stale_retry_keeps_old_timestamp_and_blocks_release_over_http(monkeypatch):
    key = endpoint._cache_key(True, True)
    snapshot = {"signals": [
        {"symbol": "TEST", "market": "stock", "timeframe": "daily", "direction": "buy",
         "confidence": 0.9, "boosted_score": 88, "decision_verdict": "release",
         "bar_confirmed": True, "bar_close_at": "2026-01-01T09:00:00Z", "execution_status": "tradable"}
    ], "generated_at": "2026-01-01T09:01:00Z"}
    snapshot_stamp = time.monotonic() - 200
    monkeypatch.setattr(endpoint, "_cache", (key, snapshot))
    monkeypatch.setattr(endpoint, "_cache_at", snapshot_stamp)
    monkeypatch.setattr(endpoint, "_rebuild_in_flight", set())
    monkeypatch.setattr(endpoint, "_rebuild_retry_at", {})
    tasks = []

    async def failed_rebuild(key, factory):
        tasks.append(key)
        endpoint._rebuild_in_flight.discard(key)

    monkeypatch.setattr(endpoint, "_run_background_rebuild", failed_rebuild)
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/signals")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for _ in range(2):
            response = await client.get("/signals")
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["generated_at"] == snapshot["generated_at"]
            assert data["no_signal_reason"] == "stale_snapshot"
            assert data["summary"]["actionable_count"] == 0
            assert data["signals"][0]["is_actionable"] is False
            assert data["signals"][0]["direction"] == "wait"
            assert data["signals"][0]["observed_direction"] == "buy"
            await asyncio.sleep(0)
    assert endpoint._cache_at == snapshot_stamp
    assert snapshot["signals"][0]["decision_verdict"] == "release"
    assert len(tasks) == 1


@pytest.mark.asyncio
async def test_inflight_snapshot_is_never_used_for_other_parameter_key(monkeypatch):
    sleeper = asyncio.create_task(asyncio.sleep(10))
    monkeypatch.setattr(endpoint, "_cache", None)
    monkeypatch.setattr(endpoint, "_cold_start_build_task", sleeper)
    monkeypatch.setattr(endpoint, "_cold_start_key", "True|True")
    factory = AsyncMock()
    try:
        assert await endpoint._get_cached_report("False|True", factory) == (None, None)
        factory.assert_not_awaited()
    finally:
        sleeper.cancel()
        await asyncio.gather(sleeper, return_exceptions=True)


@pytest.mark.asyncio
async def test_symbol_models_are_not_reused_and_probabilities_are_not_class_labels(monkeypatch):
    conn = object.__new__(MLSignalConnector)
    conn._trained_models = {}
    conn.DEFAULT_MODELS = {"stock": [{"model_name": "test", "task": "classification"}]}
    upward = SimpleNamespace(is_fitted=True, predict=lambda _: PredictionResult(
        predictions=[1], probabilities=[[.49, .51]]))
    downward = SimpleNamespace(is_fitted=True, predict=lambda _: PredictionResult(
        predictions=[0], probabilities=[[.7, .3]]))
    invalid = SimpleNamespace(is_fitted=True, predict=lambda _: PredictionResult(
        predictions=[1], probabilities=None))
    models = {"A": upward, "B": downward, "C": invalid}
    conn._model_loader = SimpleNamespace(get_model=AsyncMock(side_effect=lambda symbol, **_: models[symbol]))
    for symbol, direction, score, confidence in (("A", "buy", .51, .02), ("B", "sell", .7, .4)):
        result = await conn.predict(SimpleNamespace(symbol=symbol, to_feature_matrix=lambda: None), "stock")
        assert result.value["direction"] == direction
        assert result.value["ml_score"] == score
        assert result.value["confidence"] == confidence
    result = await conn.predict(SimpleNamespace(symbol="C", to_feature_matrix=lambda: None), "stock")
    assert not result.value["models_used"]
    assert result.value["note"] == "all_models_failed"
    assert conn._trained_models == {}



@pytest.mark.asyncio
async def test_research_stock_artifact_does_not_get_queried_or_vote(monkeypatch):
    from services import quant_signal_orchestrator as service

    connector_getter = AsyncMock(side_effect=AssertionError("no connector should be touched"))
    monkeypatch.setattr(service, "_get_ml_connector", connector_getter)
    engine = object.__new__(service.QuantSignalOrchestrator)
    assert await engine._get_ml_predictions([SimpleNamespace(symbol="A", market="stock")]) == {}
    connector_getter.assert_not_called()
