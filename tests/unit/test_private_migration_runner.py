from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.private_single_user_preflight import PreflightConfig
from scripts.run_private_migrations import MigrationGuardError, guard_private_migration

ROOT = Path(__file__).resolve().parents[2]


def _private_config(*, database_name: str = "tse_quant_private") -> PreflightConfig:
    return PreflightConfig(
        environment="development",
        private_mode=True,
        auth_disabled=False,
        registration_open=False,
        database_url=f"postgresql+asyncpg://postgres:secret@localhost/{database_name}",
        redis_url="redis://localhost:6379/0",
        brsapi_enabled=False,
        brsapi_api_key="",
        brsapi_base_url="https://api.brsapi.ir",
        brsapi_verify_ssl=True,
        brsapi_daily_limit=1500,
        brsapi_five_min_limit=300,
        private_database_name="",
        private_database_confirmed=False,
        secret_key="a-real-development-secret",
        gold_api_token_salt="a-real-gold-salt",
        job_queue_enabled=False,
        job_queue_token="",
    )


def test_private_migration_requires_explicit_confirmation() -> None:
    try:
        guard_private_migration(_private_config(), confirmed=False)
    except MigrationGuardError as exc:
        assert "explicit confirmation" in str(exc)
    else:
        raise AssertionError("migration guard accepted an unconfirmed operation")


def test_private_migration_rejects_generic_database_without_identity_marker() -> None:
    config = _private_config(database_name="my_first_db")

    try:
        guard_private_migration(config, confirmed=True)
    except MigrationGuardError as exc:
        assert "private_single_user_preflight" in str(exc)
    else:
        raise AssertionError("migration guard accepted an unconfirmed database")


def test_private_migration_accepts_confirmed_private_database() -> None:
    config = _private_config()
    guard_private_migration(config, confirmed=True)


def test_runner_can_be_invoked_directly_for_help() -> None:
    result = subprocess.run(
        [sys.executable, "scripts/run_private_migrations.py", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "confirm-private-migration" in result.stdout
