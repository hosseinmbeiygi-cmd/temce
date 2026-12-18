from datetime import date, timedelta

from services.single_symbol_report_backtest import run_baseline_backtest


def _flat(n=45):
    return [{"date": date(2026, 1, 1) + timedelta(days=i), "open": 100,
             "high": 100, "low": 100, "close": 100} for i in range(n)]


def test_signal_at_close_enters_next_open_and_stop_wins_same_bar():
    rows = _flat()
    rows[20].update(high=106, close=105)
    rows[21].update(open=104, low=95, high=115, close=105)
    result = run_baseline_backtest(rows)
    assert result["status"] == "ok"
    trade = result["recent_trades"][0]
    assert trade["signal_date"] == rows[20]["date"].isoformat()
    assert trade["entry_date"] == rows[21]["date"].isoformat()
    assert trade["exit_reason"] == "both_touched_stop_first"
    assert trade["exit_price"] == 98.8
    assert trade["net_return_pct"] < -5


def test_gap_stop_at_open_never_uses_later_target():
    rows = _flat()
    rows[20].update(high=106, close=105)
    rows[21].update(open=105, low=102, high=106, close=105)
    rows[22].update(open=92, low=89, high=117, close=101)
    trade = run_baseline_backtest(rows)["recent_trades"][0]
    assert trade["exit_reason"] == "stop_gap"
    assert trade["exit_price"] == 92


def test_no_fabricated_returns_for_insufficient_or_no_closed_trades():
    assert run_baseline_backtest(_flat(39))["status"] == "insufficient_history"
    rows = _flat()
    rows[-1].update(close=104, high=104)
    result = run_baseline_backtest(rows)
    assert result["status"] == "no_closed_trades"
    assert result["unfilled_signal_date"] == rows[-1]["date"].isoformat()
    assert result["realized_net_return_pct"] is None


def test_invalid_or_duplicate_records_fail_closed():
    rows = _flat()
    rows[3]["open"] = None
    assert run_baseline_backtest(rows)["invalid_row_index"] == 3
    rows = _flat()
    rows[4]["date"] = rows[3]["date"]
    assert run_baseline_backtest(rows)["status"] == "invalid_history"


def test_tiny_positive_net_return_counts_as_win_even_when_display_rounds_to_zero():
    rows = _flat(40)
    rows[20].update(high=106, close=105)
    # Entry open is 100. The tenth held close is just above fee break-even;
    # no stop/target touched, and the positive net rounds to 0.0000%.
    close = 100 * 1.005 / 0.995 * (1 + 1e-8)
    rows[30].update(high=close, close=close)
    result = run_baseline_backtest(rows)
    assert result["trades_count"] == 1
    assert result["recent_trades"][0]["net_return_pct"] == 0
    assert result["win_rate_pct"] == 100
