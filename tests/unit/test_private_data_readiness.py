import importlib.util
import sys
from datetime import date, datetime, time
from pathlib import Path

module_path = Path(__file__).resolve().parents[2] / "scripts" / "check_private_data_readiness.py"
spec = importlib.util.spec_from_file_location("check_private_data_readiness", module_path)
assert spec is not None and spec.loader is not None
gate = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = gate
spec.loader.exec_module(gate)

DAY = date(2026, 12, 6)
LAST_DAY = date(2026, 12, 5)
CANDLES = [(LAST_DAY, "1405-09-14", 10, 12, 9, 11, 120, 1100),
           (DAY, "1405-09-15", 11, 13, 10, 12, 140, 1600)]


def test_price_contract_reports_source_window_and_hashes():
    price, replay = gate.validate_prices(CANDLES, list(CANDLES), start=LAST_DAY, end=DAY, min_bars=2)
    assert price["status"] == replay["status"] == "PASS"
    assert price["source"] == "public.vw_daily_history_adjusted"
    assert price["last_trade_day"] == DAY
    assert replay["first_sha256"] == replay["second_sha256"]
    assert replay["engine_replayed"] is False


def test_duplicates_changed_reads_and_stale_price_are_no_go():
    latest_missing, _ = gate.validate_prices(CANDLES[:1], CANDLES[:1], start=LAST_DAY, end=DAY, min_bars=2)
    duplicate, changed = gate.validate_prices(CANDLES + CANDLES[1:], CANDLES, start=LAST_DAY, end=DAY, min_bars=2)
    assert latest_missing["status"] == duplicate["status"] == changed["status"] == "NO-GO"


def test_invalid_ohlc_and_nonfinite_payload_are_no_go():
    bad = [CANDLES[0], (*CANDLES[1][:3], float("nan"), *CANDLES[1][4:])]
    price, replay = gate.validate_prices(bad, bad, start=LAST_DAY, end=DAY, min_bars=2)
    assert price["status"] == replay["status"] == "NO-GO"


def test_freshness_requires_expected_local_cutoff():
    assert gate.validate_freshness(datetime(2026, 12, 6, 13), DAY, time(13))["status"] == "PASS"
    assert gate.validate_freshness(datetime(2026, 12, 6, 12, 59), DAY, time(13))["status"] == "NO-GO"
    assert gate.validate_freshness(None, DAY, time(13))["status"] == "NO-GO"


def test_no_go_takes_priority_over_unknown():
    assert gate.report_result({"x": {"status": "NO-GO"}, "y": {"status": "UNKNOWN"}}) == "NO-GO"
    assert gate.report_result({"x": {"status": "PASS"}, "y": {"status": "UNKNOWN"}}) == "UNKNOWN"


def test_coverage_contract_uses_overlap_and_fails_on_any_price_difference():
    report = {"schema_version": 1, "trade_date": DAY.isoformat(),
              "counts": {"official_traded_ids": 100, "overlap": 99, "matched": 99, "mismatched": 0}}
    assert gate.validate_coverage(report, DAY, 0.99)["status"] == "PASS"
    assert gate.validate_coverage(report, LAST_DAY, 0.99)["status"] == "UNKNOWN"
    report["counts"]["matched"] = 98
    report["counts"]["mismatched"] = 1
    assert gate.validate_coverage(report, DAY, 0.99)["status"] == "NO-GO"


async def test_real_engine_smoke_replays_same_economic_results():
    bars = [(date(2026, 12, 4), "1405-09-13", 8, 11, 7, 9, 100, 800), *CANDLES]
    replay = await gate.check_engine_replay("DEMO", bars)
    assert replay["status"] == "PASS"
    assert replay["engine_replayed"] and not replay["production_strategy_replayed"]
    assert replay["first_fills"] == replay["second_fills"] == 2
    assert replay["first_sha256"] == replay["second_sha256"]


async def test_engine_smoke_skips_insufficient_data():
    assert (await gate.check_engine_replay("DEMO", CANDLES))["status"] == "UNKNOWN"


def test_schema_gate_matches_branch_heads_without_order_assumptions():
    assert gate.compare_schema_versions(["a", "b"], ["b", "a"])["status"] == "PASS"
    assert gate.compare_schema_versions(["older"], ["newer"])["status"] == "NO-GO"
    assert gate.compare_schema_versions([], ["newer"])["status"] == "UNKNOWN"
