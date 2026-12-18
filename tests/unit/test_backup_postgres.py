import pytest

import scripts.backup_postgres as backup


def test_parse_pg_url_supports_asyncpg_and_encoded_credentials() -> None:
    parsed = backup._parse_pg_url(
        "postgresql+asyncpg://user:p%40ss%3Aword@db.example:5433/market?sslmode=require"
    )

    assert parsed == {
        "host": "db.example",
        "port": "5433",
        "dbname": "market",
        "user": "user",
        "password": "p@ss:word",
    }


def test_resolve_backup_path_rejects_escape(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path)
    safe = backup._resolve_backup_path("market_backup.dump")

    assert safe == (tmp_path / "market_backup.dump").resolve()
    for unsafe_name in ("..\\outside.dump", "../outside.dump", "nested/market_backup.dump", "C:\\outside.dump"):
        with pytest.raises(ValueError, match="outside backup directory"):
            backup._resolve_backup_path(unsafe_name)


def test_restore_requires_explicit_isolated_target(monkeypatch) -> None:
    monkeypatch.delenv("TEMCE_RESTORE_TARGET", raising=False)
    monkeypatch.setenv("ENV", "development")

    with pytest.raises(RuntimeError, match="isolated"):
        backup._assert_isolated_restore_target()


def test_restore_rejects_production_even_with_target_flag(monkeypatch) -> None:
    monkeypatch.setenv("TEMCE_RESTORE_TARGET", "isolated")
    monkeypatch.setenv("TEMCE_RESTORE_ENV_ID", "test-env-1")
    monkeypatch.setenv("TEMCE_RESTORE_DATABASE", "temce_test")
    monkeypatch.setenv("ENV", "production")

    with pytest.raises(RuntimeError, match="production"):
        backup._assert_isolated_restore_target()


def test_restore_requires_explicit_environment_and_database_identity(monkeypatch) -> None:
    monkeypatch.setenv("TEMCE_RESTORE_TARGET", "isolated")
    monkeypatch.delenv("TEMCE_RESTORE_ENV_ID", raising=False)
    monkeypatch.delenv("TEMCE_RESTORE_DATABASE", raising=False)
    monkeypatch.setenv("ENV", "development")

    with pytest.raises(RuntimeError, match="environment ID and database name"):
        backup._assert_isolated_restore_target()


def test_restore_rejects_database_identity_mismatch(monkeypatch) -> None:
    monkeypatch.setenv("TEMCE_RESTORE_TARGET", "isolated")
    monkeypatch.setenv("TEMCE_RESTORE_ENV_ID", "test-env-1")
    monkeypatch.setenv("TEMCE_RESTORE_DATABASE", "temce_test")
    monkeypatch.setenv("ENV", "development")

    with pytest.raises(RuntimeError, match="does not match DATABASE_URL"):
        backup._assert_isolated_restore_target({"dbname": "different_db"})


def test_restore_rejects_nonlocal_database_host_even_when_marked_isolated(monkeypatch) -> None:
    monkeypatch.setenv("TEMCE_RESTORE_TARGET", "isolated")
    monkeypatch.setenv("TEMCE_RESTORE_ENV_ID", "test-env-1")
    monkeypatch.setenv("TEMCE_RESTORE_DATABASE", "temce_test")
    monkeypatch.setenv("ENV", "development")

    with pytest.raises(RuntimeError, match="local isolated"):
        backup._assert_isolated_restore_target({"host": "production-db.example", "dbname": "temce_test"})


def test_restore_rejects_database_name_without_isolation_marker(monkeypatch) -> None:
    monkeypatch.setenv("TEMCE_RESTORE_TARGET", "isolated")
    monkeypatch.setenv("TEMCE_RESTORE_ENV_ID", "test-env-1")
    monkeypatch.setenv("TEMCE_RESTORE_DATABASE", "market")
    monkeypatch.setenv("ENV", "development")

    with pytest.raises(RuntimeError, match="isolated database name"):
        backup._assert_isolated_restore_target({"host": "127.0.0.1", "dbname": "market"})


def test_restore_accepts_explicit_local_isolated_target(monkeypatch) -> None:
    monkeypatch.setenv("TEMCE_RESTORE_TARGET", "isolated")
    monkeypatch.setenv("TEMCE_RESTORE_ENV_ID", "test-env-1")
    monkeypatch.setenv("TEMCE_RESTORE_DATABASE", "temce_test")
    monkeypatch.setenv("ENV", "development")

    backup._assert_isolated_restore_target({"host": "127.0.0.1", "dbname": "temce_test"})
