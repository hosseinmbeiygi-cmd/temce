"""Write a code-derived BrsApi endpoint/data ownership inventory."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from brsapi.endpoint_inventory import build_endpoint_inventory


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("artifacts/brsapi_endpoint_inventory.json"),
    )
    args = parser.parse_args()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": "repository code: brsapi.config, parsers, models, jobs, services",
        "endpoint_count": len(build_endpoint_inventory()),
        "endpoints": build_endpoint_inventory(),
    }
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {output} ({payload['endpoint_count']} endpoints)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
