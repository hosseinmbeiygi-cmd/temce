from datetime import UTC, date, timedelta
from decimal import Decimal

import pytest

from scripts.audit_tsetmc_coverage import _FIELDS, _day_bounds, audit

_DAY = date(2026, 12, 6)


def _pair(ins_id, volume=10):
    local = dict.fromkeys(_FIELDS, 10)
    local.update(ins_id=str(ins_id), symbol="X", trade_volume=volume)
    official = {value: local[key] for key, value in _FIELDS.items()}
    official.update(insCode=ins_id, dEven=0)
    return local, official


def test_newest_snapshot_counts_once_and_inactive_extras_do_not_fail():
    a, o = _pair(100000000000000000)
    inactive, _ = _pair(2, 0)
    old = dict(a, price_close=3)
    result = audit(_DAY, [a, old, inactive], [o])
    assert result["passed"]
    assert result["counts"]["local_snapshot_rows"] == 3
    assert result["counts"]["local_unique_ids"] == 2
    assert result["counts"]["matched"] == 1
    assert result["local_only_ids"] == ["2"]


def test_coverage_and_field_mismatches_are_separate():
    a, o = _pair(1)
    _, missed = _pair(2)
    a.update(price_close=None, trade_volume=11, trade_value=Decimal("10.4"))
    result = audit(_DAY, [a], [o, missed], 0.5)
    assert not result["passed"]
    assert result["coverage"]["actual"] == 0.5
    assert result["missing_official_ids"] == ["2"]
    assert result["mismatches"][0]["fields"] == {
        "price_close": {"kind": "missing_local", "local": None, "reference": "10"},
        "trade_volume": {"kind": "different", "local": "11", "reference": "10"},
    }


def test_default_coverage_fails_even_when_overlapping_data_matches():
    a, o = _pair(1)
    _, missed = _pair(2)
    assert not audit(_DAY, [a], [o, missed])["passed"]
    assert audit(_DAY, [a], [o, missed], 0.5)["passed"]


def test_duplicate_wrong_day_and_empty_reference_are_operational_errors():
    a, o = _pair(1)
    with pytest.raises(ValueError, match="duplicate"):
        audit(_DAY, [a], [o, o])
    with pytest.raises(ValueError, match="different date"):
        audit(_DAY, [a], [dict(o, dEven=20261205)])
    with pytest.raises(ValueError, match="no traded"):
        audit(_DAY, [a], [])


def test_tehran_day_uses_previous_utc_evening():
    start, end = _day_bounds(_DAY)
    assert start.utcoffset() == timedelta(hours=3, minutes=30)
    assert start.astimezone(UTC).isoformat() == "2026-12-05T20:30:00+00:00"
    assert end.astimezone(UTC).isoformat() == "2026-12-06T20:30:00+00:00"
