"""Fail-closed validation for PostgreSQL databases used by tests.

This module intentionally contains no connection code.  It only validates the
target before pytest is allowed to probe or mutate a database.
"""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "postgres", "timescaledb"})
_ISOLATED_NAME_MARKERS = ("test", "isolated", "qa", "temp")


def validate_isolated_test_database_url(
    url: str | None,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool | str:
    """Return ``True`` only for an explicitly confirmed local test database.

    The function never returns or embeds the URL, username, password, host or
    database name in an error message.  This keeps collection output free of
    credentials while making the default app database fail closed.
    """

    env = environ or {}
    if not url or not url.strip():
        return "isolated test database URL is not configured"

    try:
        parsed = urlsplit(url.strip())
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        dbname = unquote(parsed.path.lstrip("/").split("/", 1)[0]).lower()
    except Exception:
        return "could not parse isolated test database URL"

    if scheme not in {"postgresql", "postgresql+asyncpg", "postgres"}:
        return "isolated test database must use PostgreSQL"
    if host not in _ALLOWED_HOSTS:
        return "isolated test database host is not local or an approved test service"
    if not dbname or not any(marker in dbname for marker in _ISOLATED_NAME_MARKERS):
        return "isolated test database name must contain test, isolated, qa, or temp"
    if env.get("TEMCE_TEST_DATABASE_CONFIRMED", "").strip().lower() != "true":
        return "explicit TEMCE_TEST_DATABASE_CONFIRMED=true is required"

    return True
