"""5,000-scenario screener resilience suite over audited Tehran candles.

The suite is offline and does not call a provider or the database.  Scenario
metadata and historical bars come from the audited local BrsApi clean set;
missing historical fixtures fail closed instead of falling back to synthetic
market data.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

from services.smart_screener_v2 import SmartScreenerV2
from tests.stress.historical_fixtures import HistoricalTemplate, load_cleaned_daily_templates

SCENARIO_COUNT = 5_000
MINIMUM_HISTORICAL_BARS = 60


@lru_cache(maxsize=1)
def _historical_templates() -> tuple[HistoricalTemplate, ...]:
    return load_cleaned_daily_templates(
        limit=None,
        minimum_bars=MINIMUM_HISTORICAL_BARS,
    )


def _template(seed: int) -> HistoricalTemplate:
    templates = _historical_templates()
    return templates[seed % len(templates)]


def _history(seed: int, bars: int) -> list[dict[str, Any]]:
    template = _template(seed)
    rows = template.bars[-bars:]
    return [
        {
            "date": row["date"],
            "price_close": row["close"],
            "price_high": row["high"],
            "price_low": row["low"],
            "price_open": row["open"],
            "volume": row["volume"],
            "value": round(float(row["close"]) * float(row["volume"]), 2),
        }
        for row in rows
    ]


def _assert_valid_result(result: Any, history_size: int) -> None:
    assert -1.0 <= float(result.composite_score) <= 1.0
    assert 0 <= result.analytics_bars <= history_size
    for field in ("last_price", "change_pct", "volume", "value"):
        assert math.isfinite(float(getattr(result, field)))
    if result.rsi is not None:
        assert math.isfinite(float(result.rsi))


@pytest.mark.timeout(180)
def test_smart_screener_5000_scenarios() -> None:
    screener = SmartScreenerV2()
    templates = _historical_templates()
    records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []

    for scenario in range(SCENARIO_COUNT):
        template = _template(scenario)
        # Use the audited registered symbol as the input key; only the
        # scenario index varies, so the test exercises Persian identifiers
        # rather than hiding them behind synthetic S0000 names.
        symbol = template.symbol
        halted = scenario % 17 == 0
        history_size = 60 if scenario % 3 else 30
        state = "ممنوع-متوقف" if halted else "مجاز"
        instrument = {"symbol": symbol, "name": symbol, "market": "بورس", "industry": "فلزات"}
        latest = template.bars[-1]
        close = float(latest["close"])
        volume = float(latest["volume"])
        quote = {
            "symbol": symbol,
            "close": close,
            "last_price": close,
            "high": float(latest["high"]),
            "low": float(latest["low"]),
            "change": 0.0,
            "volume": volume,
            "value": close * volume,
            "pe_ratio": 4.0 + (scenario % 30) / 10,
            "state": state,
        }
        filters = [{"field": "volume", "operator": "gte", "value": volume}]

        try:
            results, _ = screener.batch_analyze(
                instruments=[instrument],
                market_watch=[quote],
                history_map={symbol: _history(scenario, history_size)},
                filters=filters,
                min_score=-1.0,
                limit=5,
            )
            if halted:
                assert results == []
            else:
                for result in results:
                    assert result.symbol == symbol
                    _assert_valid_result(result, history_size)
            records.append({
                "scenario": scenario,
                "input_symbol": symbol,
                "source_symbol": template.symbol,
                "source_path": template.source_path.as_posix(),
                "state": state,
                "history_bars": history_size,
                "status": "PASSED",
                "returned": len(results),
            })
        except Exception as exc:  # keep all failures in the audit artifact
            failure = {
                "scenario": scenario,
                "input_symbol": symbol,
                "source_symbol": template.symbol,
                "source_path": template.source_path.as_posix(),
                "state": state,
                "error": repr(exc),
            }
            failures.append(failure)
            records.append({**failure, "status": "FAILED"})

    output = Path("artifacts/stress/screener_5000_results.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "scenario_count": SCENARIO_COUNT,
        "data_source": "data/brsapi_cleaned/tsetmc-fund-candlestick",
        "historical_template_count": len(templates),
        "synthetic_fallback": False,
        "passed": SCENARIO_COUNT - len(failures),
        "failed": len(failures),
        "failures": failures,
        "scenarios": records,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    assert not failures, f"screener stress failures: {failures[:3]}"

