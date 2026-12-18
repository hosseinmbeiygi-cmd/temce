from __future__ import annotations

import json
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from jobs.post_market_integrity import IntegrityReport
from scripts import post_market_integrity


def test_direct_cli_help_works_from_repository_root() -> None:
    root = Path(__file__).parents[3]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "post_market_integrity.py"), "--help"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "post-market data integrity audit" in result.stdout


async def test_run_writes_machine_readable_report(monkeypatch, tmp_path: Path) -> None:
    report = IntegrityReport(
        source="brsapi_historical_daily",
        checked=2,
        valid=2,
        counts={},
        issues=[],
        gap_ranges=[],
    )

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    @asynccontextmanager
    async def fake_factory():
        yield FakeSession()

    async def fake_audit(session, *, max_gap_days):
        assert isinstance(session, FakeSession)
        assert max_gap_days == 7
        return report

    monkeypatch.setattr(post_market_integrity.database, "async_session_factory", fake_factory)
    monkeypatch.setattr(post_market_integrity, "audit_historical_daily", fake_audit)
    output = tmp_path / "post_market_integrity.json"

    exit_code = await post_market_integrity.run(output_path=output)

    assert exit_code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["report"]["ok"] is True
    assert payload["report"]["checked"] == 2


async def test_run_returns_failure_without_hiding_integrity_issues(monkeypatch, tmp_path: Path) -> None:
    report = IntegrityReport(
        source="brsapi_historical_daily",
        checked=1,
        valid=0,
        counts={"negative_volume": 1},
        issues=[],
        gap_ranges=[],
    )

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

    @asynccontextmanager
    async def fake_factory():
        yield FakeSession()

    async def fake_audit(*_args, **_kwargs):
        return report

    monkeypatch.setattr(post_market_integrity.database, "async_session_factory", fake_factory)
    monkeypatch.setattr(post_market_integrity, "audit_historical_daily", fake_audit)
    output = tmp_path / "post_market_integrity.json"

    exit_code = await post_market_integrity.run(output_path=output)

    assert exit_code == 1
    assert json.loads(output.read_text(encoding="utf-8"))["report"]["ok"] is False
