from __future__ import annotations

from pathlib import Path


def test_live_option_symbol_summary_uses_feed_aggregates_not_fixed_ratios() -> None:
    source = Path("apps/api/endpoints/options.py").read_text(encoding="utf-8")

    assert "FILTER (WHERE LOWER(option_type) = 'call')" in source
    assert "FILTER (WHERE LOWER(option_type) = 'put')" in source
    assert "SUM(open_interest)" in source
    assert "itm_contracts" in source
    assert "atm_contracts" in source
    assert "otm_contracts" in source
