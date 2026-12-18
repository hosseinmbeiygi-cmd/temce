#!/usr/bin/env python
"""Run the read-only post-market data integrity audit.

The command never repairs or writes market rows.  It only reads the daily
BrsApi table and writes a JSON audit artifact.  A non-zero exit code means an
operator must review the report before downstream signals/backtests use the
data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Direct ``python scripts/post_market_integrity.py`` execution puts only the
# scripts directory on sys.path. Add the repository root before importing
# application packages; module execution from tests remains unchanged.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import database
from jobs.post_market_integrity import audit_historical_daily


async def run(
    *,
    output_path: str | Path = "artifacts/operational/post_market_integrity.json",
    max_gap_days: int = 7,
) -> int:
    if database.async_session_factory is None:
        await database.init_database()
    if database.async_session_factory is None:
        raise RuntimeError("database is not initialized; no integrity audit was run")

    async with database.async_session_factory() as session:
        report = await audit_historical_daily(session, max_gap_days=max_gap_days)

    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "read_only": True,
        "report": report.as_dict(),
    }
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report.ok else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="artifacts/operational/post_market_integrity.json")
    parser.add_argument("--max-gap-days", type=int, default=7)
    args = parser.parse_args()
    try:
        exit_code = asyncio.run(run(output_path=args.output, max_gap_days=args.max_gap_days))
    except Exception as exc:
        raise SystemExit(f"post-market integrity audit not run: {exc}") from exc
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
