from __future__ import annotations

from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_scheduled_backup_is_fail_safe_and_skipped_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from jobs.definitions import post_market_backup_job as module

    monkeypatch.delenv("TEMCE_BACKUP_ENABLED", raising=False)
    called = False

    def unexpected_backup() -> Path:
        nonlocal called
        called = True
        return Path("should-not-exist.dump")

    monkeypatch.setattr(module, "create_backup", unexpected_backup)

    result = await module._run_scheduled_backup()

    assert result.skipped is True
    assert result.success is False
    assert result.data == {"enabled": False}
    assert called is False


@pytest.mark.asyncio
async def test_enabled_scheduled_backup_returns_safe_artifact_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jobs.definitions import post_market_backup_job as module

    backup_path = tmp_path / "market_backup_20261204_150000.dump"
    backup_path.write_bytes(b"test backup")
    monkeypatch.setenv("TEMCE_BACKUP_ENABLED", "true")
    monkeypatch.setattr(module, "create_backup", lambda: backup_path)
    monkeypatch.setattr(module, "verify_backup", lambda _name: None)

    result = await module._run_scheduled_backup()

    assert result.success is True
    assert result.skipped is False
    assert result.data == {"enabled": True, "filename": backup_path.name, "size_bytes": 11}


@pytest.mark.asyncio
async def test_enabled_scheduled_backup_verifies_archive_before_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jobs.definitions import post_market_backup_job as module

    backup_path = tmp_path / "market_backup_20261204_150000.dump"
    backup_path.write_bytes(b"test backup")
    verified: list[str] = []
    monkeypatch.setenv("TEMCE_BACKUP_ENABLED", "true")
    monkeypatch.setattr(module, "create_backup", lambda: backup_path)
    monkeypatch.setattr(module, "verify_backup", lambda name: verified.append(name))

    result = await module._run_scheduled_backup()

    assert result.success is True
    assert verified == [backup_path.name]


@pytest.mark.asyncio
async def test_archive_verification_failure_does_not_report_backup_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from jobs.definitions import post_market_backup_job as module

    backup_path = tmp_path / "market_backup_20261204_150000.dump"
    backup_path.write_bytes(b"test backup")
    monkeypatch.setenv("TEMCE_BACKUP_ENABLED", "true")
    monkeypatch.setattr(module, "create_backup", lambda: backup_path)
    monkeypatch.setattr(module, "verify_backup", lambda _name: (_ for _ in ()).throw(RuntimeError("invalid archive")))

    result = await module._run_scheduled_backup()

    assert result.success is False
    assert result.error == "scheduled backup failed"


@pytest.mark.asyncio
async def test_scheduled_backup_does_not_expose_provider_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobs.definitions import post_market_backup_job as module

    monkeypatch.setenv("TEMCE_BACKUP_ENABLED", "true")

    def failed_backup() -> Path:
        raise RuntimeError("password=secret-value database://private-host")

    monkeypatch.setattr(module, "create_backup", failed_backup)

    result = await module._run_scheduled_backup()

    assert result.success is False
    assert result.skipped is False
    assert result.error == "scheduled backup failed"
    assert "secret-value" not in result.to_dict().__repr__()
