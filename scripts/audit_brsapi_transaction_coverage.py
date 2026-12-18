"""Read-only coverage audit for raw BrsApi transaction artifacts versus PostgreSQL."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._db import psycopg2_connect
from scripts.import_brsapi_transaction_artifacts import _history_expectations

TABLE = "public.brsapi_intraday_trades"


def build_symbol_coverage(
    symbol: str,
    expected: dict[str, tuple[int, int]],
    existing: dict[str, tuple[int, int]],
) -> dict[str, Any]:
    complete: list[str] = []
    partial: list[str] = []
    missing: list[str] = []
    for day, totals in sorted(expected.items(), reverse=True):
        stored = existing.get(day)
        if stored == totals:
            complete.append(day)
        elif stored is None or stored == (0, 0):
            missing.append(day)
        else:
            partial.append(day)
    total = len(expected)
    return {
        "symbol": symbol,
        "expected_days": total,
        "complete_days": len(complete),
        "partial_days": len(partial),
        "missing_days": len(missing),
        "coverage_pct": round((len(complete) / total * 100) if total else 0.0, 2),
        "complete_day_list": complete,
        "partial_day_list": partial,
        "missing_day_list": missing,
    }


def audit_run(run_dir: Path, report_path: Path) -> dict[str, Any]:
    expectations_by_symbol = {
        path.stem: _history_expectations(path)
        for path in sorted((run_dir / "history").glob("*.json"))
    }
    existing_by_symbol: dict[str, dict[str, tuple[int, int]]] = {
        symbol: {} for symbol in expectations_by_symbol
    }
    with psycopg2_connect(application_name="temce_audit_brsapi_transaction_coverage") as conn:
        conn.set_session(readonly=True, autocommit=True)
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT symbol, trade_date, count(*), coalesce(sum(volume), 0) "
                f"FROM {TABLE} WHERE symbol = ANY(%s) GROUP BY symbol, trade_date",
                (list(expectations_by_symbol),),
            )
            for symbol, trade_date, count, volume in cur.fetchall():
                existing_by_symbol.setdefault(symbol, {})[str(trade_date)] = (
                    int(count),
                    int(volume or 0),
                )
    symbols = [
        build_symbol_coverage(symbol, expected, existing_by_symbol.get(symbol, {}))
        for symbol, expected in expectations_by_symbol.items()
    ]
    report = {
        "run_dir": str(run_dir),
        "database_read_only": True,
        "symbols": symbols,
        "summary": {
            "symbols": len(symbols),
            "expected_days": sum(item["expected_days"] for item in symbols),
            "complete_days": sum(item["complete_days"] for item in symbols),
            "partial_days": sum(item["partial_days"] for item in symbols),
            "missing_days": sum(item["missing_days"] for item in symbols),
        },
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    report = audit_run(args.run_dir, args.report or args.run_dir / "db_coverage_report.json")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
