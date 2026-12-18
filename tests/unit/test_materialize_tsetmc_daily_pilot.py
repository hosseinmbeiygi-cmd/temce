from __future__ import annotations

import gzip
import hashlib
import json
from datetime import date

import pytest

from scripts import materialize_tsetmc_daily_pilot as m


def _pilot(root, *, bad_id=False, bad_ohlc=False):
    code = "12345678901234567"
    catalog = ",".join([code, "IRO1FOLD0001", "", "", "", "FOLD"] + [""] * 12)
    catalog = catalog.encode("utf-8")
    (root / "catalog.raw.txt.gz").write_bytes(gzip.compress(catalog))
    sample = {
        "insCode": code, "dEven": 20261206, "hEven": 94559, "priceFirst": 100,
        "priceMax": 110, "priceMin": 95, "pClosing": 103, "pDrCotVal": 104,
        "priceYesterday": 99, "zTotTran": 10, "qTotTran5J": 50, "qTotCap": 5000,
    }
    second = dict(sample, dEven=20261205, zTotTran=0, qTotTran5J=0)
    third = dict(sample, dEven=20261202)
    if bad_ohlc:
        third["priceFirst"] = 0
    if bad_id:
        third["insCode"] = "321"
    payload = json.dumps({"closingPriceDaily": [sample, second, third]}).encode()
    file = root / (code + ".json.gz")
    file.write_bytes(gzip.compress(payload))
    manifest = {
        "catalog_source": m._CATALOG_URL,
        "pilot_only": True, "retrieved_at_utc": "2026-12-06T21:06:41+00:00",
        "catalog_sha256": hashlib.sha256(catalog).hexdigest(), "catalog_unique_ids": 1,
        "series": [{
            "symbol": "FOLD", "ins_code": code, "source": m._SERIES_URL.format(code), "status": "ok",
            "sha256": hashlib.sha256(payload).hexdigest(), "rows": 3, "traded_days": 2,
            "first": 20261202, "last": 20261206, "first_traded": 20261202, "last_traded": 20261206,
        }],
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return code, file


def test_pilot_hashes_and_filters_non_trading_or_bad_prices(tmp_path):
    code, _ = _pilot(tmp_path, bad_ohlc=True)
    rows, report = m.load_pilot(tmp_path)
    assert rows[0][:4] == (code, date(2026, 12, 6), "IRO1FOLD0001", "FOLD")
    assert rows[0][4].isoformat() == "09:45:59"
    assert rows[0][8] == 103
    assert report["counts"] == {
        "source_rows": 3, "source_traded_rows": 2,
        "untraded_rows_skipped": 1, "invalid_ohlc_or_clock": 1,
    }
    assert report["execution_status"] == "unknown"


def test_rejects_bad_hash_and_wrong_instrument(tmp_path):
    _, file = _pilot(tmp_path)
    file.write_bytes(gzip.compress(b"not the verified raw file"))
    with pytest.raises(m.ArchiveError, match="SHA256"):
        m.load_pilot(tmp_path)
    _pilot(tmp_path, bad_id=True)
    with pytest.raises(m.ArchiveError, match="wrong instrument"):
        m.load_pilot(tmp_path)


def test_dry_run_never_touches_db_and_sql_is_append_only(tmp_path, monkeypatch, capsys):
    import sys

    _pilot(tmp_path)
    monkeypatch.setattr(sys, "argv", ["tool", "--archive", str(tmp_path)])

    def fail(_rows):
        raise AssertionError("database touched")

    monkeypatch.setattr(m, "apply_append_only", fail)
    assert m.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and not result["database_written"] and result["eligible_rows"] == 2
    assert "ON CONFLICT (ins_code, trade_date) DO NOTHING" in m.INSERT_SQL
    assert "execution_status = 'unknown'" in m.CREATE_SQL
