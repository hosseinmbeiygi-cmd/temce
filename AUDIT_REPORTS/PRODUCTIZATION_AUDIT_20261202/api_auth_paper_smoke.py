"""Loopback auth, free-user, and paper-trading smoke with exact cleanup."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
import sys
from urllib.request import Request, urlopen

from sqlalchemy import text

sys.path.insert(0, ".")

from core.database import close_database, init_database, session_scope


BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:18000"
suffix = datetime.now(UTC).strftime("%Y%m%d%H%M%S%f")
username = f"codex_e2e_{suffix}"[:50]
email = f"{username}@example.test"
password = "CodexE2E!2026Strong"


def request(method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urlopen(Request(f"{BASE}{path}", data=data, headers=headers, method=method), timeout=20) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


async def cleanup(user_id: str) -> None:
    await init_database()
    try:
        async with session_scope() as session:
            await session.execute(text("DELETE FROM tenant_memberships WHERE user_id = :user_id"), {"user_id": user_id})
            await session.execute(text("DELETE FROM users WHERE id = :user_id"), {"user_id": user_id})
    finally:
        await close_database()


status, registered = request(
    "POST",
    "/api/v1/auth/register",
    {"username": username, "email": email, "password": password, "full_name": "Codex E2E"},
)
if status != 200 or not registered.get("success"):
    raise SystemExit(f"register failed: status={status} body={registered}")
user_id = registered["data"]["user"]["id"]
token = registered["data"]["access_token"]

try:
    status, me = request("GET", "/api/v1/auth/me", token=token)
    print(f"register/me status={status} success={me.get('success')} user={me.get('data', {}).get('username')}")
    if status != 200 or not me.get("success"):
        raise SystemExit(f"me failed: {me}")

    status, logged_in = request(
        "POST", "/api/v1/auth/login", {"username": username, "password": password}
    )
    print(f"login status={status} success={logged_in.get('success')}")
    if status != 200 or not logged_in.get("success"):
        raise SystemExit(f"login failed: {logged_in}")

    status, paper = request("GET", "/api/v1/paper-trading/dashboard", token=token)
    print(f"paper_dashboard status={status} success={paper.get('success')}")
    if status != 200 or not paper.get("success"):
        raise SystemExit(f"paper dashboard failed: {paper}")
finally:
    asyncio.run(cleanup(user_id))
    print(f"cleanup user_id={user_id}")
