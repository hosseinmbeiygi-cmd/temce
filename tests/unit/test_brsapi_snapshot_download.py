"""Tests for the bounded, database-free AllSymbols download command."""

from __future__ import annotations

import pytest

from core.result import Result
from scripts import download_brsapi_snapshot as snapshot
from scripts.download_brsapi_snapshot import normalize_types


def test_normalize_types_returns_all_five_groups_once() -> None:
    assert normalize_types("5, 1, 5,3,2,4") == ("1", "2", "3", "4", "5")


def test_normalize_types_rejects_unknown_group() -> None:
    with pytest.raises(ValueError, match="1, 2, 3, 4, 5"):
        normalize_types("1,9")


def test_normalize_types_deduplicates_before_counting_requests() -> None:
    assert normalize_types("1,2,3,4,5,1") == ("1", "2", "3", "4", "5")


@pytest.mark.asyncio
async def test_provider_block_stops_remaining_market_types_without_network_retries(
    monkeypatch, tmp_path
) -> None:
    calls: list[str] = []

    class FakeClient:
        async def fetch(self, _endpoint, *, params):
            calls.append(params["type"])
            return Result.fail("provider blocked", code="provider_blocked")

    fake_client = FakeClient()

    async def get_fake_client():
        return fake_client

    async def close_fake_client():
        return None

    monkeypatch.setattr(snapshot, "get_client", get_fake_client)
    monkeypatch.setattr(snapshot, "close_client", close_fake_client)
    monkeypatch.setattr(snapshot.brsapi_settings, "enabled", True)
    monkeypatch.setattr(snapshot.brsapi_settings, "api_key", "test-key")
    monkeypatch.setattr(snapshot.brsapi_settings, "verify_ssl", True)

    report = await snapshot.download_snapshot(
        types=("1", "2", "3"),
        output_dir=tmp_path,
    )

    assert calls == ["1"]
    assert report["status"] == "provider_blocked"
    assert report["attempted"] == 1
    assert report["completed"] == 0
    assert report["output_files_written"] == 0


def test_write_attempt_report_is_atomic_and_contains_no_api_key(tmp_path) -> None:
    destination = tmp_path / "attempt.json"

    snapshot.write_attempt_report(
        destination,
        {"status": "provider_blocked", "error": "https://example.test?key=test-key"},
    )

    assert destination.exists()
    assert "test-key" not in destination.read_text(encoding="utf-8")
    assert "[REDACTED]" in destination.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.tmp"))


def test_provider_blocked_snapshot_has_nonzero_cli_exit_code() -> None:
    assert snapshot.cli_exit_code({"status": "provider_blocked"}) != 0
