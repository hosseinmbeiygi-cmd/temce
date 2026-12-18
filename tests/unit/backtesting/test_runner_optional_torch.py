"""Regression: daily simulator must not cold-load the optional ML runtime."""

import builtins
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from backtesting.hybrid.hybrid_simulator import HybridMarketSimulator, HybridResult
from backtesting.runner import BacktestRunner
from core.result import Result
from tests.unit.backtesting.test_engine_runner import _bars, _BuyFirstBar


async def test_daily_simulator_does_not_request_cold_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    original_import = builtins.__import__
    requested = []

    def record_import(name, *args, **kwargs):
        if name == "torch":
            requested.append(name)
            raise ModuleNotFoundError(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", record_import)
    result = await BacktestRunner().run("simulator", strategy=_BuyFirstBar(), data=_bars())

    assert result["total_trades"] == 1
    assert requested == []


async def test_daily_simulator_seeds_an_already_loaded_torch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    torch = Mock()
    torch.cuda.is_available.return_value = False
    monkeypatch.setitem(sys.modules, "torch", torch)

    result = await BacktestRunner().run(
        "simulator", strategy=_BuyFirstBar(), data=_bars(), seed=17,
    )

    assert result["total_trades"] == 1
    torch.manual_seed.assert_called_once_with(17)
    torch.use_deterministic_algorithms.assert_called_once_with(True, warn_only=True)
@pytest.mark.parametrize("load_torch", [False, True])
async def test_hybrid_only_loads_cold_torch_on_opt_in(
    monkeypatch: pytest.MonkeyPatch, load_torch: bool,
) -> None:
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    original_import = builtins.__import__
    torch = Mock()
    torch.cuda.is_available.return_value = False

    def fake_import(name, *args, **kwargs):
        if name == "torch":
            return torch
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    engine = HybridMarketSimulator()
    monkeypatch.setattr(engine, "run", AsyncMock(return_value=Result.ok(HybridResult())))
    kwargs = {"load_torch": True} if load_torch else {}
    result = await BacktestRunner().run(engine, seed=29, **kwargs)

    assert result["engine"] == "hybrid"
    if load_torch:
        torch.manual_seed.assert_called_once_with(29)
    else:
        torch.manual_seed.assert_not_called()
