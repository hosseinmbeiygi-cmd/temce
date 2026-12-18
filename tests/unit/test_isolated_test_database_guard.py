"""Tests for the fail-closed database gate used by pytest DB tests."""

from __future__ import annotations

import os

from tests._database_guard import validate_isolated_test_database_url


def _check(url: str, monkeypatch) -> bool | str:
    return validate_isolated_test_database_url(url, environ=os.environ)


def test_application_database_is_rejected_even_when_postgres_is_reachable(monkeypatch):
    monkeypatch.setenv("TEMCE_TEST_DATABASE_CONFIRMED", "true")

    result = _check("postgresql+asyncpg://user:secret@127.0.0.1:5432/my_first_db", monkeypatch)

    assert isinstance(result, str)
    assert "isolated" in result.lower()


def test_local_explicitly_confirmed_isolated_database_is_allowed(monkeypatch):
    monkeypatch.setenv("TEMCE_TEST_DATABASE_CONFIRMED", "true")

    result = _check("postgresql+asyncpg://user:secret@127.0.0.1:5432/temce_isolated_test", monkeypatch)

    assert result is True


def test_missing_confirmation_is_rejected_without_disclosing_credentials(monkeypatch):
    monkeypatch.delenv("TEMCE_TEST_DATABASE_CONFIRMED", raising=False)
    url = "postgresql+asyncpg://user:secret@postgres:5432/temce_test"

    result = _check(url, monkeypatch)

    assert isinstance(result, str)
    assert "confirmed" in result.lower()
    assert "secret" not in result


def test_external_host_and_non_postgres_are_rejected(monkeypatch):
    monkeypatch.setenv("TEMCE_TEST_DATABASE_CONFIRMED", "true")

    external = _check("postgresql+asyncpg://user:secret@db.example.com:5432/temce_test", monkeypatch)
    sqlite = _check("sqlite+aiosqlite:///temce_test.db", monkeypatch)

    assert isinstance(external, str)
    assert "host" in external.lower()
    assert isinstance(sqlite, str)
    assert "postgres" in sqlite.lower()
