from datetime import date
from decimal import Decimal

from services.single_symbol_report_metrics import build_market_summary


def test_describes_mixed_last_and_close_using_exact_irr_and_flows():
    x = build_market_summary([
        {"date": "2026-12-05", "close": 76969, "volume": 1355303},
        {"date": date(2026, 12, 6), "close": Decimal("76905"), "last": 77403,
         "open": 79130, "high": 79130, "low": 75300, "volume": 1861613,
         "turnover": 143167157773, "buy_retail_value": 61557620830,
         "sell_retail_value": 105069212288, "source": "TSETMC"},
    ], fund_nav={"date": "2026-12-06", "value": 77994, "source": "Fund"})
    assert x["source"] == "TSETMC"
    assert x["as_of"] == "2026-12-06"
    assert x["changes_pct"]["close_vs_previous_pct"] == -0.0832
    assert x["changes_pct"]["last_vs_previous_close_pct"] == 0.5639
    assert x["retail_flow"]["latest_net_irr"] == -43511591458
    assert x["levels"]["session_low"] == 75300
    assert x["nav"]["last_vs_nav_pct"] == -0.7578


def test_missing_values_are_not_replaced_by_zero_or_old_nav():
    x = build_market_summary([
        {"date": "2026-12-05", "close": 90, "volume": 1000, "buy_retail_value": 0, "sell_retail_value": 0},
        {"date": "2026-12-06", "close": 100, "volume": 20, "buy_retail_value": 100},
    ], fund_nav={"date": "2026-12-05", "nav": 95})
    assert x["retail_flow"]["latest_net_irr"] is None
    assert x["retail_flow"]["five_recorded_sessions_samples"] == 1
    assert x["liquidity"]["previous_20_mean_volume"] is None
    assert x["nav"]["last_vs_nav_pct"] is None
    assert x["nav"]["close_vs_nav_pct"] is None


def test_never_falls_back_to_old_day_for_conflicting_latest_rows():
    x = build_market_summary([
        {"date": "2026-12-06", "close": 100},
        {"date": "2026-12-05", "close": 90},
        {"date": "2026-12-06", "close": 200},
        {"date": "not a date", "close": 600},
    ])
    assert x["status"] == "partial"
    assert x["as_of"] == "2026-12-06"
    assert x["latest"]["close"] is None
    assert x["coverage"] == {"dated_sessions": 2, "conflicting_dates": 1, "invalid_dates": 1}


def test_current_volume_excluded_and_zero_is_valid_when_exchange_reports_it():
    rows = [{"date": date(2026, 11, i), "volume": 20, "close": 100,
             "buy_retail_value": 30, "sell_retail_value": 25} for i in range(1, 21)]
    x = build_market_summary(rows + [{"date": date(2026, 11, 21), "volume": 0,
                                    "close": 100, "buy_retail_value": 0, "sell_retail_value": 1}])
    assert x["liquidity"]["previous_20_mean_volume"] == 20
    assert x["liquidity"]["volume_vs_previous_20_mean"] == 0
    assert x["retail_flow"]["five_recorded_sessions_net_irr"] == 19
    assert x["changes_pct"]["close_20_recorded_sessions_pct"] == 0


def test_empty_summary():
    assert build_market_summary([])["status"] == "unavailable"
