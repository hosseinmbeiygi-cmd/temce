from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from jobs.audit_brsapi_ingestion import audit_brsapi_tree


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_audit_filters_nav_and_intraday_records_without_touching_database(tmp_path: Path) -> None:
    source = tmp_path / "brsapi"
    cleaned = tmp_path / "cleaned"
    _write(source / "nav" / "Nav_1.json", {"l18": "صندوق", "psubtran": 100, "predtran": 99})
    _write(source / "nav" / "Nav_2.json", {"l18": "فقط‌نام", "psubtran": 0, "predtran": None})
    _write(
        source / "tsetmc-intraday-trades" / "ticks.json",
        [
            {"row": 1, "time": "09:01:00", "price": 100, "volume": 10, "canceled": 0},
            {"row": 2, "time": "09:02:00", "price": -1, "volume": 10, "canceled": 0},
        ],
    )

    report = audit_brsapi_tree(source, cleaned, write_cleaned=True)

    assert report["files_seen"] == 3
    assert report["records_accepted"] == 2
    assert report["records_rejected"] == 2
    assert report["by_dataset"]["nav"]["rejected_records"] == 1
    assert report["by_dataset"]["intraday"]["rejected_records"] == 1
    assert (cleaned / "nav" / "Nav_1.json").exists()
    assert not (cleaned / "nav" / "Nav_2.json").exists()
    cleaned_ticks = json.loads(
        (cleaned / "tsetmc-intraday-trades" / "ticks.json").read_text(encoding="utf-8")
    )
    assert len(cleaned_ticks) == 1


def test_audit_validates_candles_symbols_and_five_level_order_book(tmp_path: Path) -> None:
    source = tmp_path / "brsapi"
    cleaned = tmp_path / "cleaned"
    _write(
        source / "tsetmc-fund-candlestick" / "candles.json",
        {
            "l18": "نماد",
            "candle_daily_adjusted": [
                {"date": "1405-09-01", "open": 10, "high": 12, "low": 9, "close": 11, "volume": 100},
                {"date": "1405-09-02", "open": 10, "high": 8, "low": 9, "close": 11, "volume": 100},
            ],
        },
    )
    _write(
        source / "AllSymbols.json",
        [
            {"l18": "فولاد", "isin": "IRO1", "pd1": 100, "po1": 101, "qd1": 10, "qo1": 20},
            {"l18": "بدون‌شناسه", "isin": "", "pd1": -1, "po1": 101, "qd1": 10, "qo1": 20},
        ],
    )

    report = audit_brsapi_tree(source, cleaned, write_cleaned=True)

    assert report["by_dataset"]["candlestick"]["accepted_records"] == 1
    assert report["by_dataset"]["all_symbols"]["accepted_records"] == 1
    assert report["records_rejected"] == 2
    candle_payload = json.loads(
        (cleaned / "tsetmc-fund-candlestick" / "candles.json").read_text(encoding="utf-8")
    )
    assert len(candle_payload["candle_daily_adjusted"]) == 1
    symbols = json.loads((cleaned / "AllSymbols.json").read_text(encoding="utf-8"))
    assert [row["l18"] for row in symbols] == ["فولاد"]


def test_audit_rejects_malformed_and_unknown_data_without_creating_clean_copy(tmp_path: Path) -> None:
    source = tmp_path / "brsapi"
    cleaned = tmp_path / "cleaned"
    broken = source / "tsetmc-intraday-trades" / "broken.json"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("{not-json", encoding="utf-8")
    _write(source / "unknown" / "payload.json", {"unexpected": True})

    report = audit_brsapi_tree(source, cleaned, write_cleaned=True)

    assert report["files_rejected"] == 2
    assert report["error_samples"]
    assert report["by_dataset"]["nav"]["files"] == 0
    assert report["by_dataset"]["all_symbols"]["files"] == 0
    assert not (cleaned / "unknown" / "payload.json").exists()


def test_direct_cli_invocation_does_not_shadow_stdlib_types(tmp_path: Path) -> None:
    source = tmp_path / "brsapi"
    cleaned = tmp_path / "cleaned"
    report = tmp_path / "audit.json"
    _write(
        source / "nav" / "Nav_valid.json",
        {"l18": "صندوق", "psubtran": 100, "predtran": 99},
    )

    repo_root = Path(__file__).parents[3]
    result = subprocess.run(
        [
            sys.executable,
            str(repo_root / "jobs" / "audit_brsapi_ingestion.py"),
            "--source",
            str(source),
            "--cleaned",
            str(cleaned),
            "--report",
            str(report),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert report.exists()
    assert json.loads(result.stdout)["files_seen"] == 1


def test_empty_intraday_payload_is_valid_but_contains_no_records(tmp_path: Path) -> None:
    source = tmp_path / "brsapi"
    cleaned = tmp_path / "cleaned"
    _write(source / "tsetmc-intraday-trades" / "no_trades.json", [])

    report = audit_brsapi_tree(source, cleaned, write_cleaned=True)

    assert report["files_valid"] == 1
    assert report["files_rejected"] == 0
    assert report["records_total"] == 0
    assert report["empty_files"] == 1
    assert report["by_dataset"]["intraday"]["empty_files"] == 1
    assert json.loads(
        (cleaned / "tsetmc-intraday-trades" / "no_trades.json").read_text(encoding="utf-8")
    ) == []

