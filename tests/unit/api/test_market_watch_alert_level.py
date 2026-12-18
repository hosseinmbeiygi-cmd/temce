"""Regression coverage for the market-watch alert level contract."""

from apps.api.endpoints.market_watch import _build_stock_money_flow


def test_stock_money_flow_exposes_last_price_for_alert_thresholds() -> None:
    rows = [
        {
            "symbol": "فولاد",
            "name": "فولاد مبارکه",
            "buy_real_volume": 2_000_000,
            "sell_real_volume": 1_000_000,
            "price_last": 12_345,
        }
    ]

    result = _build_stock_money_flow(rows)

    assert result["inflow"] == [
        {"symbol": "فولاد", "name": "فولاد مبارکه", "value": 12, "price": 12_345.0}
    ]

