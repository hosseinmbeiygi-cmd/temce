"""TDD contracts for importing the cleaned BrsApi tree."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from jobs.import_cleaned_brsapi import (
    assert_cleaned_import_root,
    assert_import_schema_ready,
    build_cleaned_import_plan,
    import_cleaned_candlesticks,
    import_cleaned_intraday,
    iter_candlestick_rows,
    iter_intraday_rows,
)


def test_execute_import_rejects_a_root_outside_the_canonical_cleaned_tree(tmp_path):
    with pytest.raises(ValueError, match="data[\\/]brsapi_cleaned"):
        assert_cleaned_import_root(tmp_path)


@pytest.mark.asyncio
async def test_execute_import_requires_schema_head_0143():
    result = MagicMock()
    result.scalars.return_value.all.return_value = ["0140"]
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    with pytest.raises(RuntimeError, match="0143"):
        await assert_import_schema_ready(session)


@pytest.mark.asyncio
async def test_execute_import_accepts_schema_head_0143():
    result = MagicMock()
    result.scalars.return_value.all.return_value = ["0143"]
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)

    await assert_import_schema_ready(session)


def _write_candle(path, *, symbol="فولاد", candle_type=3):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "l18": symbol,
                "type": candle_type,
                "candle_daily_adjusted": [
                    {
                        "date": "1405-09-08",
                        "open": 100,
                        "high": 110,
                        "low": 95,
                        "close": 105,
                        "volume": 1234,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_cleaned_candlestick_row_has_stable_identity_and_normalized_date(tmp_path):
    path = tmp_path / "tsetmc-fund-candlestick" / "sample.json"
    _write_candle(path)

    rows = list(iter_candlestick_rows(path))

    assert rows == [
        {
            "symbol": "فولاد",
            "date": "1405-09-08",
            "time": None,
            "open": 100.0,
            "high": 110.0,
            "low": 95.0,
            "close": 105.0,
            "volume": 1234,
            "count": None,
            "candle_type": "3",
            "shamsi_date": "1405-09-08",
        }
    ]


def test_intraday_row_has_stable_replay_key_from_source_identity(tmp_path):
    root = tmp_path / "cleaned"
    path = root / "tsetmc-intraday-trades" / "tsetmc-intraday-trades_0001_فولاد_1405-09-08_2026-12-04_10-00-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps([{"row": 1, "time": "09:01:00", "price": 100, "volume": 2, "canceled": 0}]),
        encoding="utf-8",
    )

    rows = list(iter_intraday_rows(path))

    assert rows[0]["symbol"] == "فولاد"
    assert rows[0]["trade_date"] == "1405-09-08"
    assert rows[0]["source_key"]
    assert len(rows[0]["source_key"]) == 64
    assert rows == list(iter_intraday_rows(path))


def test_plan_reports_intraday_as_importable_after_additive_key_contract(tmp_path):
    root = tmp_path / "cleaned"
    path = root / "tsetmc-intraday-trades" / "tsetmc-intraday-trades_0001_فولاد_1405-09-08_2026-12-04_10-00-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"row": 1, "time": "09:01:00", "price": 100, "volume": 2}]), encoding="utf-8")

    plan = build_cleaned_import_plan(root)

    assert plan.candlestick_rows == 0
    assert plan.intraday_files == 1
    assert plan.intraday_importable is True
    assert plan.intraday_blocker is None


def test_plan_ignores_candlestick_manifests(tmp_path):
    root = tmp_path / "cleaned"
    manifest = root / "tsetmc-fund-candlestick-manifest" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"rows_inserted": 1}), encoding="utf-8")

    plan = build_cleaned_import_plan(root)

    assert plan.candlestick_files == 0
    assert plan.candlestick_rows == 0


def test_direct_cli_invocation_does_not_shadow_stdlib_types(tmp_path):
    repo_root = Path(__file__).parents[3]
    result = subprocess.run(
        [
            sys.executable,
            str(repo_root / "jobs" / "import_cleaned_brsapi.py"),
            "--root",
            str(tmp_path),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert '"intraday_importable": true' in result.stdout


@pytest.mark.asyncio
async def test_import_uses_candlestick_unique_conflict_target(tmp_path, monkeypatch):
    path = tmp_path / "tsetmc-fund-candlestick" / "sample.json"
    _write_candle(path)
    calls = []

    async def fake_bulk_upsert(session, model, rows, **kwargs):
        calls.append((session, model, list(rows), kwargs))
        return type("Result", (), {"attempted": 1, "written": 1, "chunks": 1, "deduplicated": 0})()

    monkeypatch.setattr("jobs.import_cleaned_brsapi.bulk_upsert", fake_bulk_upsert)
    result = await import_cleaned_candlesticks(object(), tmp_path)

    assert result.attempted == 1
    assert calls[0][3]["conflict_target"] == ["symbol", "date", "time", "candle_type"]
    assert calls[0][3]["on_conflict"] == "update"


@pytest.mark.asyncio
async def test_import_uses_intraday_source_key_conflict_target(tmp_path, monkeypatch):
    path = tmp_path / "tsetmc-intraday-trades" / "tsetmc-intraday-trades_0001_فولاد_1405-09-08_2026-12-04_10-00-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"row": 1, "time": "09:01:00", "price": 100, "volume": 2}]), encoding="utf-8")
    calls = []

    async def fake_bulk_upsert(session, model, rows, **kwargs):
        calls.append((session, model, list(rows), kwargs))
        return type("Result", (), {"attempted": 1, "written": 1, "chunks": 1, "deduplicated": 0})()

    monkeypatch.setattr("jobs.import_cleaned_brsapi.bulk_upsert", fake_bulk_upsert)
    result = await import_cleaned_intraday(object(), tmp_path)

    assert result.attempted == 1
    assert calls[0][3]["conflict_target"] == ["source_key", "gregorian_date"]
    assert calls[0][3]["on_conflict"] == "update"
    assert calls[0][2][0]["source_key"]
