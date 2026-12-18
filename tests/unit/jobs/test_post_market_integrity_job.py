from __future__ import annotations

import json

import pytest

from jobs.post_market_integrity import IntegrityIssue, IntegrityReport


def _report(*, clean: bool) -> IntegrityReport:
    return IntegrityReport(
        source="brsapi_historical_daily",
        checked=1,
        valid=1 if clean else 0,
        counts={} if clean else {"non_positive_price": 1},
        issues=[] if clean else [IntegrityIssue("non_positive_price", "فملی", "1405-09-13")],
        gap_ranges=[],
    )


@pytest.mark.asyncio
async def test_post_market_job_writes_clean_audit_report(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from jobs.definitions import post_market_integrity_job as module

    async def fake_audit(_session, *, max_gap_days: int):
        assert max_gap_days == 7
        return _report(clean=True)

    monkeypatch.setattr(module, "audit_historical_daily", fake_audit)
    result = await module._run_post_market_integrity(object(), tmp_path / "integrity.json")

    assert result.success is True
    assert json.loads((tmp_path / "integrity.json").read_text(encoding="utf-8"))["ok"] is True


@pytest.mark.asyncio
async def test_post_market_job_fails_closed_when_audit_finds_anomaly(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from jobs.definitions import post_market_integrity_job as module

    async def fake_audit(_session, *, max_gap_days: int):
        return _report(clean=False)

    monkeypatch.setattr(module, "audit_historical_daily", fake_audit)
    result = await module._run_post_market_integrity(object(), tmp_path / "integrity.json")

    assert result.success is False
    assert result.data["ok"] is False
    assert result.data["counts"] == {"non_positive_price": 1}


def test_job_is_exported_for_scheduler_discovery() -> None:
    from jobs.definitions import PostMarketIntegrityJob

    assert PostMarketIntegrityJob.__name__ == "PostMarketIntegrityJob"
