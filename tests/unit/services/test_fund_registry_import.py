"""TDD contract for the external fund-registry CSV importer."""

from datetime import date

import pytest

from services.fund_registry_import import (
    load_fund_registry_csv,
    normalize_registration_no,
    parse_fund_registry_row,
)


def test_registration_number_is_stable_without_csv_decimal_suffix():
    assert normalize_registration_no("11853.0") == "11853"
    assert normalize_registration_no(12093) == "12093"


def test_parse_row_preserves_registry_identity_and_typed_fields():
    row = parse_fund_registry_row({
        "regNo": "11853.0",
        "fundName": "آوان ژرف آگاه",
        "fundNameEn": "Avan",
        "fundType": "0",
        "navRed": "106263.0",
        "navSub": "107313.0",
        "netAsset": "33576087434025.0",
        "units": "315969552.0",
        "recordDate": "2026-12-17T00:00:00",
        "initiationDate": "2021-08-30T00:00:00",
        "manager": "سبدگردان آگاه",
        "custodian": "حسابرس",
        "guarantor": "----",
        "portfolioStock": "69.86",
        "portfolioBond": "0.0",
        "portfolioCash": "5.42",
        "day30Return": "27.69",
        "day90Return": "48.55",
        "day365Return": "211.91",
        "estimatedEarningRate": "0.0",
        "webSite": "",
    })
    assert row["registration_no"] == "11853"
    assert row["fund_name"] == "آوان ژرف آگاه"
    assert row["nav_redemption"] == 106263.0
    assert row["units"] == 315969552
    assert row["record_date"] == date(2026, 12, 17)
    assert row["initiation_date"] == date(2021, 8, 30)
    assert row["symbol"] is None


def test_load_csv_rejects_duplicate_or_missing_registration_numbers(tmp_path):
    path = tmp_path / "funds.csv"
    path.write_text(
        "regNo,fundName\n11853.0,one\n11853.0,two\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate registration_no"):
        load_fund_registry_csv(path)
