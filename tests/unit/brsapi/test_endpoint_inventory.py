from __future__ import annotations

from brsapi.endpoint_inventory import build_endpoint_inventory


def test_inventory_covers_every_configured_brsapi_endpoint() -> None:
    inventory = build_endpoint_inventory()

    assert len(inventory) >= 24
    names = {row["name"] for row in inventory}
    assert {"ALL_SYMBOLS", "SYMBOL_DETAIL", "HISTORY_PRICE", "HISTORY_REALLEGAL"} <= names


def test_inventory_exposes_shared_paths_as_distinct_data_contracts() -> None:
    rows = {
        row["name"]: row
        for row in build_endpoint_inventory()
        if row["path"] == "/Tsetmc/History.php"
    }

    assert rows["HISTORY_PRICE"]["table"] == "brsapi_historical_daily"
    assert rows["HISTORY_REALLEGAL"]["table"] == "brsapi_historical_real_legal"
    assert rows["HISTORY_PRICE"]["parser"] != rows["HISTORY_REALLEGAL"]["parser"]


def test_inventory_lists_schema_fields_and_consumers() -> None:
    rows = {row["name"]: row for row in build_endpoint_inventory()}

    symbol = rows["SYMBOL_DETAIL"]
    assert {"symbol", "isin", "code_12", "board", "sector"} <= set(symbol["fields"])
    assert symbol["table"] == "brsapi_symbol_details"
    assert symbol["consumers"]


def test_inventory_marks_removed_gold_currency_pro_as_disabled() -> None:
    rows = {row["name"]: row for row in build_endpoint_inventory()}

    gold_currency_pro = rows["GOLD_CURRENCY_PRO"]
    assert gold_currency_pro["status"] == "removed-provider-403"
    assert any("disabled" in job for job in gold_currency_pro["jobs"])
