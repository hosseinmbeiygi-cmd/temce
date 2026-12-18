"""API boundary: options responses must be JSON-safe (no Infinity/NaN).

``Starlette``'s ``JSONResponse`` serialises with ``allow_nan=False``, so a single
non-finite Greek turns a 200 into a 500 for every consumer. These tests call the
route handlers directly and assert the whole payload survives
``json.dumps(..., allow_nan=False)``.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.endpoints.options import (
    MarginLeg,
    MarginRequest,
    calculate_greeks,
    check_parity,
    position_margin,
    pricing,
    router,
)
from services.options_analytics import VolatilityAnalyzer


def _assert_json_safe(payload: Any) -> None:
    json.dumps(payload, allow_nan=False)


async def test_greeks_endpoint_is_json_safe_for_underflowing_inputs() -> None:
    response = await calculate_greeks(S=100.0, K=100.0, T=1e-300, r=0.2, sigma=1e-300)

    assert response.success is True
    _assert_json_safe(response.model_dump())


async def test_pricing_endpoint_is_json_safe_for_underflowing_inputs() -> None:
    response = await pricing(S=100.0, K=100.0, T=1e-300, r=0.2, sigma=1e-300)

    assert response.success is True
    assert response.data is not None
    assert response.data["call_price"] == 0.0
    assert response.data["put_price"] == 0.0
    _assert_json_safe(response.model_dump())


async def test_margin_endpoint_charges_an_undercovered_position() -> None:
    body = MarginRequest(
        legs=[
            MarginLeg(
                leg_type="stock", direction="long",
                underlying_price=10_000.0, quantity=1_000,  # shares
            ),
            MarginLeg(
                leg_type="call", direction="short", strike=10_500.0, premium=5.0,
                underlying_price=10_000.0, days_to_expiry=30,
                implied_volatility=0.3, quantity=10, contract_size=1_000,
            ),
        ]
    )

    response = await position_margin(body)

    assert response.success is True
    assert response.data is not None
    assert response.data["strategy_type"] != "covered_call"
    assert response.data["total_initial_margin"] > 0
    _assert_json_safe(response.model_dump())


async def test_parity_endpoint_rejects_negative_horizon() -> None:
    response = await check_parity(
        call_price=100.0, put_price=80.0, stock_price=1_000.0,
        strike=1_000.0, time_to_expiry=-1.0,
    )

    assert response.success is False
    assert response.error is not None
    _assert_json_safe(response.model_dump())


async def test_parity_endpoint_is_json_safe() -> None:
    response = await check_parity(
        call_price=120.0, put_price=30.0, stock_price=1_000.0,
        strike=950.0, time_to_expiry=0.25,
    )

    assert response.success is True
    _assert_json_safe(response.model_dump())


@pytest.fixture
def volatility_client():
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/options")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_volatility_rejects_an_object_body_without_query_parameters(volatility_client) -> None:
    response = volatility_client.post("/api/v1/options/analytics/volatility", json={
        "options_chain": [{"strike": 1_000, "price": 80, "type": "call"}],
        "stock_price": 1_000, "historical_vol": 0.35,
    })
    assert response.status_code == 422
    locations = [error["loc"] for error in response.json()["detail"]]
    assert ["query", "stock_price"] in locations
    assert ["body"] in locations


def test_volatility_accepts_list_body_and_query_parameters(volatility_client, monkeypatch) -> None:
    analyzer = Mock(spec=VolatilityAnalyzer)
    analyzer.analyze.return_value = VolatilityAnalyzer().analyze([], 1_234, 0.42)
    monkeypatch.setattr("apps.api.endpoints.options.get_volatility_analyzer", lambda: analyzer)
    chain = [{"strike": 1_000, "price": 80, "type": "call"}]
    response = volatility_client.post(
        "/api/v1/options/analytics/volatility?stock_price=1234&historical_vol=0.42", json=chain,
    )
    assert response.status_code == 200
    assert response.json()["data"]["historical_vol"] == 42.0
    analyzer.analyze.assert_called_once_with(chain, 1_234.0, 0.42)


@pytest.mark.parametrize(("price", "average_iv", "iv_higher"), [(80, 30.6, False), (150, 67.1, True)])
def test_volatility_serializes_real_solver_results(volatility_client, price, average_iv, iv_higher) -> None:
    response = volatility_client.post(
        "/api/v1/options/analytics/volatility?stock_price=1000&historical_vol=0.35",
        json=[{"strike": 1_000, "price": price, "type": "call"}],
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["success"] is True
    assert payload["data"]["average_iv"] == pytest.approx(average_iv)
    assert payload["data"]["historical_vol"] == 35.0
    assert payload["data"]["iv_higher"] is iv_higher
    _assert_json_safe(payload)


def test_volatility_solver_results_use_native_scalars() -> None:
    result = VolatilityAnalyzer().analyze([{"strike": 1_000, "price": 80, "type": "call"}], 1_000, 0.35)
    assert type(result["average_iv"]) is float
    assert type(result["iv_hv_spread"]) is float
    assert type(result["iv_higher"]) is bool
    assert type(result["iv_surface"][0]["iv"]) is float
    _assert_json_safe(result)


def test_volatility_omits_a_non_converged_iv(volatility_client) -> None:
    response = volatility_client.post(
        "/api/v1/options/analytics/volatility?stock_price=1000&historical_vol=0.35",
        json=[{"strike": 1_000, "price": 1_001, "type": "call"}],
    )
    assert response.status_code == 200
    assert response.json()["data"]["iv_surface"] == []
    assert response.json()["data"]["historical_vol"] == 35.0
    _assert_json_safe(response.json())
