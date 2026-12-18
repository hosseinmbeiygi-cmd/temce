import asyncio
import json

import pytest

from scripts.download_brsapi_trade_days_background import (
    AUTOMOTIVE_SYMBOLS,
    BrsApiEndpoints,
    resolve_symbols,
    run,
)


def test_default_automotive_symbols_are_five_unique_symbols():
    assert resolve_symbols(None) == AUTOMOTIVE_SYMBOLS
    assert len(AUTOMOTIVE_SYMBOLS) == 5
    assert len(set(AUTOMOTIVE_SYMBOLS)) == 5


def test_explicit_symbols_are_trimmed_and_deduplicated_in_order():
    assert resolve_symbols([" خودرو ", "خساپا", "خودرو", ""]) == ("خودرو", "خساپا")


def test_failed_run_persists_terminal_status_and_error(monkeypatch, tmp_path):
    class Governor:
        async def stats(self):
            return {"global": {"daily_count": 0, "5min_count": 0}}

    class Client:
        async def start(self):
            raise RuntimeError("provider unavailable")

        async def stop(self):
            return None

    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._db_snapshot",
        lambda symbols: {"symbols": {symbol: {"transaction_days": [], "transaction_totals": {}} for symbol in symbols}},
    )
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._archive_snapshot",
        lambda symbols, root: {},
    )
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.get_budget_governor", lambda: Governor())
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.BrsApiClient", Client)

    run_dir = tmp_path / "run"
    with pytest.raises(RuntimeError, match="provider unavailable"):
        asyncio.run(run(("فملی",), 1, tmp_path, run_dir))

    progress = json.loads((run_dir / "progress.json").read_text(encoding="utf-8"))
    attempt = json.loads((run_dir / "attempt_report.json").read_text(encoding="utf-8"))
    assert progress["status"] == "failed"
    assert attempt["status"] == "failed"
    assert attempt["terminal_error"]["type"] == "RuntimeError"


def test_cancelled_run_persists_cancelled_status(monkeypatch, tmp_path):
    class Governor:
        async def stats(self):
            return {"global": {"daily_count": 0, "5min_count": 0}}

    class Client:
        async def start(self):
            raise asyncio.CancelledError()

        async def stop(self):
            return None

    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._db_snapshot",
        lambda symbols: {"symbols": {symbol: {"transaction_days": [], "transaction_totals": {}} for symbol in symbols}},
    )
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._archive_snapshot",
        lambda symbols, root: {},
    )
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.get_budget_governor", lambda: Governor())
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.BrsApiClient", Client)

    run_dir = tmp_path / "run"
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run(("فملی",), 1, tmp_path, run_dir))

    progress = json.loads((run_dir / "progress.json").read_text(encoding="utf-8"))
    assert progress["status"] == "cancelled"


def test_keyboard_interrupt_persists_interrupted_status(monkeypatch, tmp_path):
    class Governor:
        async def stats(self):
            return {"global": {"daily_count": 0, "5min_count": 0}}

    class Client:
        async def start(self):
            raise KeyboardInterrupt()

        async def stop(self):
            return None

    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._db_snapshot",
        lambda symbols: {"symbols": {symbol: {"transaction_days": [], "transaction_totals": {}} for symbol in symbols}},
    )
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._archive_snapshot",
        lambda symbols, root: {},
    )
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.get_budget_governor", lambda: Governor())
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.BrsApiClient", Client)

    run_dir = tmp_path / "run"
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(run(("فملی",), 1, tmp_path, run_dir))

    progress = json.loads((run_dir / "progress.json").read_text(encoding="utf-8"))
    assert progress["status"] == "interrupted"


def test_budget_stop_persists_terminal_attempt_report(monkeypatch, tmp_path):
    class Governor:
        async def stats(self):
            return {"global": {"daily_count": 1, "5min_count": 1}}

    class Value:
        data = {"history": True}

    class Result:
        def __init__(self, success, value=None, error_code=None, error=None):
            self.success = success
            self.value = value
            self.error_code = error_code
            self.error = error

    class Client:
        async def start(self):
            return None

        async def fetch(self, endpoint, *, params):
            if endpoint == BrsApiEndpoints.HISTORY_PRICE:
                return Result(True, Value())
            return Result(False, error_code="quota_exhausted", error="quota")

        async def stop(self):
            return None

    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._db_snapshot",
        lambda symbols: {"symbols": {symbol: {"transaction_days": [], "transaction_totals": {}} for symbol in symbols}},
    )
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._archive_snapshot",
        lambda symbols, root: {},
    )
    monkeypatch.setattr(
        "scripts.download_brsapi_trade_days_background._history_trade_totals",
        lambda payload, limit: {"1405-01-02": (1, 10)},
    )
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background._db_transaction_days", lambda symbol, days: set())
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.get_budget_governor", lambda: Governor())
    monkeypatch.setattr("scripts.download_brsapi_trade_days_background.BrsApiClient", Client)

    run_dir = tmp_path / "run"
    result = asyncio.run(run(("فملی",), 1, tmp_path, run_dir))

    assert result["status"] == "stopped_budget_or_provider"
    attempt = json.loads((run_dir / "attempt_report.json").read_text(encoding="utf-8"))
    assert attempt["status"] == "stopped_budget_or_provider"
    assert attempt["symbols_report"]["فملی"]["transaction_requests"] == 1
