"""Shared pytest configuration and environment fixes.

Auto-skip logic
---------------
Tests marked with ``@pytest.mark.needs_db`` are automatically skipped
when no PostgreSQL instance is reachable (checked once per session via
``pytest_collection_modifyitems``).  This lets developers run the
``tests/unit/`` suite locally without a running database while the full
suite (including DB-dependent tests) still runs in CI where
``services.postgres`` is configured.
"""

from __future__ import annotations

import asyncio
import os
import sys

# Set ENV=test before any app module is imported so that RateLimitMiddleware's
# bypass (`app_settings.environment == "test"`) is active during the full test
# suite.  Using setdefault lets a CI override stay in effect.
os.environ.setdefault("ENV", "test")
# Disable CSRF for tests — the httpx test client does not send browser Origin
# headers, so CSRFMiddleware would 403 every POST/PUT/PATCH/DELETE.
os.environ.setdefault("ENABLE_CSRF", "false")

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests._database_guard import validate_isolated_test_database_url

# ── UTF-8 reconfigure (Windows compat) ──────────────────────────
# On Windows the default console encoding (cp1252) cannot handle Persian text or
# emojis printed by some tests. Reconfigure stdout/stderr to UTF-8 so that
# collection and reporting do not crash with UnicodeEncodeError.


def _reconfigure_stream(stream):
    import contextlib

    with contextlib.suppress(AttributeError):
        # Python 3.7+ allows reconfiguring an existing TextIOWrapper.
        stream.reconfigure(encoding="utf-8", errors="replace")


_reconfigure_stream(sys.stdout)
_reconfigure_stream(sys.stderr)


# ── Collection exclusion: legacy standalone scripts ─────────────
# ``tests/legacy`` holds one-off scripts, not pytest tests, and they run at
# *import* time: live HTTP scans against a running API (``_tmp_api_test*.py``,
# ``test_codal_api.py``) and two modules that do
# ``sys.stdout = io.TextIOWrapper(sys.stdout.buffer, ...)``
# (``test_excel_parser.py`` / ``test_excel_parser2.py``).  That reassignment
# wraps the console's buffer, so when the original wrapper is collected the
# stream is closed out from under pytest and the whole run dies with
# ``ValueError: I/O operation on closed file`` during collection — before a
# single test executes.  CI always targets explicit paths; ignore the tree so
# a bare ``pytest`` also collects cleanly.
collect_ignore = ["legacy"]


# ── PostgreSQL availability check ───────────────────────────────
# Used by ``pytest_collection_modifyitems`` to skip ``needs_db`` tests
# when there is no reachable PostgreSQL instance.


def _db_url() -> str:
    """Return the DATABASE_URL to probe.

    The app's own configured URL is the right thing to probe: a ``needs_db``
    test exercises the endpoints that read through ``settings``. The old
    hardcoded ``market_test`` fallback made every ``needs_db`` test skip on a
    machine whose real database lives under a different name, even though it
    was reachable.
    """
    override = os.environ.get("DATABASE_URL")
    if override:
        return override
    try:
        from core.config import settings

        return settings.database_url_async
    except Exception:
        return "postgresql+asyncpg://market:market@localhost:5432/market_test"

# Test SALT for api_token when GOLD_API_TOKEN_SALT not set
os.environ.setdefault("GOLD_API_TOKEN_SALT", "test-salt-for-pytest")


def _is_postgres_reachable() -> bool:
    """Return ``True`` iff PostgreSQL responds to ``SELECT 1``.

    The check is performed synchronously (``asyncio.run``) so it can
    be called from ``pytest_collection_modifyitems`` which is a
    synchronous hook.
    """
    db_url = _db_url()

    # SQLite is always "available" locally but is not real PostgreSQL;
    # tests that need *PostgreSQL* semantics (JSONB, TimescaleDB
    # hypertables, etc.) should not run on SQLite.
    if "sqlite" in db_url:
        return False

    async def _ping() -> bool:
        engine = create_async_engine(db_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False
        finally:
            await engine.dispose()

    try:
        return asyncio.run(_ping())
    except Exception:
        return False


def validate_gold_test_db_url(
    url: str,
    *,
    app_url: str,
    allowed_hosts: set[str],
    allowed_names: set[str],
) -> bool | str:
    """Validate that *url* is a safe, allowlisted test database URL.

    Returns True on success, or an error message string on failure.
    Never prints the URL or credentials.

    Rules (all must pass; fail closed):
    1. url must differ from app_url (can't hit production).
    2. The DB hostname must be in allowed_hosts.
    3. The DB name must be in allowed_names.
    4. The DB name must contain the substring 'test'.
    """
    if url == app_url:
        return "gold test URL must differ from the application DATABASE_URL"

    # Parse host and dbname from the URL without exposing credentials.
    # Format: dialect+driver://user:pass@host:port/dbname[?params]
    try:
        after_at = url.rsplit("@", 1)[-1]        # host:port/dbname...
        host_port, rest = after_at.split("/", 1)
        host = host_port.split(":")[0]
        dbname = rest.split("?")[0].split("#")[0]
    except Exception:
        return "could not parse gold test URL (expected postgresql+asyncpg://...@host/name)"

    if host not in allowed_hosts:
        return "gold test DB host is not in GOLD_TEST_DB_ALLOWED_HOSTS"

    if dbname not in allowed_names:
        return "gold test DB name is not in GOLD_TEST_DB_ALLOWED_NAMES"

    if "test" not in dbname:
        return "gold test DB name must contain 'test' (found: name without it)"

    return True


_DB_AVAILABLE: bool | None = None  # lazy cache, set once per session
_DB_GATE_ERROR: str | None = None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip DB tests unless the target is an explicitly isolated PostgreSQL DB."""
    global _DB_AVAILABLE, _DB_GATE_ERROR  # noqa: PLW0603 — session cache is intentional

    if _DB_AVAILABLE is None:
        gate = validate_isolated_test_database_url(_db_url(), environ=os.environ)
        if gate is not True:
            _DB_GATE_ERROR = gate
            _DB_AVAILABLE = False
        else:
            _DB_AVAILABLE = _is_postgres_reachable()

    if _DB_AVAILABLE:
        return  # no need to skip anything

    for item in items:
        if item.get_closest_marker("needs_db"):
            reason = _DB_GATE_ERROR or (
                "PostgreSQL is not reachable at the configured isolated test database"
            )
            item.add_marker(
                pytest.mark.skip(
                    reason=f"{reason}; skipping test that requires an isolated database"
                )
            )
