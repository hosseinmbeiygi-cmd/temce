"""Opt-in operator probe; importing this module performs no requests."""

import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brsapi.legacy_guard import LegacyProviderDisabled, guarded_get, require_live_enabled


def main() -> int:
    load_dotenv(ROOT / ".env")
    try:
        config = require_live_enabled()
        response = guarded_get(
            "https://api.brsapi.ir/Codal/Announcement.php",
            params={'key': config.api_key, 'l18': 'فولاد', 'date_start': '1405-01-01', 'date_end': '1405-05-01', 'page': 1},
            timeout=30,
            allow_redirects=False,
        )
    except LegacyProviderDisabled as exc:
        print(f"BrsApi skipped: {exc}")
        return 2
    except requests.RequestException as exc:
        print(f"BrsApi transport error: {type(exc).__name__}")
        return 1

    print(f"status: {response.status_code}")
    if response.status_code != 200:
        return 1
    data = response.json()
    print(f"count_announcement: {data.get('count_announcement', 0)}")
    print(f"got: {len(data.get('announcement', []))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
