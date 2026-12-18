"""Black-box loopback smoke for the private-use API surface."""

from __future__ import annotations

import json
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen


BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18000"


def get(path: str) -> tuple[int, dict]:
    request = Request(f"{BASE}{path}", headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


for path, expected in (
    ("/api/v1/health/live", 200),
    ("/api/v1/health/ready", 200),
    ("/openapi.json", 200),
    ("/api/v1/symbols/search?q=%D9%81%D9%88%D9%84%D8%A7%D8%AF&limit=3", 200),
):
    status, body = get(path)
    print(f"{path} status={status} success={body.get('success')}")
    if status != expected:
        raise SystemExit(f"unexpected status for {path}: {status}")
