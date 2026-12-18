import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.endpoints import data_admin
from services import tsetmc_backfill_control as c


def test_disabled_has_no_side_effect(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "OUT", tmp_path / "not-created")
    monkeypatch.setattr(c, "_available", lambda: False)
    assert c.status()["state"] == "disabled"
    with pytest.raises(c.BackfillUnavailable, match="disabled"):
        c.start()
    assert not c.OUT.exists()


def test_status_respects_worker_lock_and_ignores_other_logs(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "OUT", tmp_path)
    monkeypatch.setattr(c, "_available", lambda: True)
    monkeypatch.setattr(c.shutil, "disk_usage", lambda _: SimpleNamespace(free=c.FLOOR))
    @contextmanager
    def held(*args, **kwargs):
        yield False
    monkeypatch.setattr(c, "_lock", held)
    event = {"event": "inserted", "symbol": "sample", "day": "2026-12-06", "rows": 23}
    (tmp_path / "market_priority_resume2.stdout.jsonl").write_text(json.dumps(event) + "\n{")
    (tmp_path / "market_priority_malicious.stdout.jsonl").write_text('{"event":"stopped"}')
    state = c.status()
    assert state["state"] == "running" and state["last_insert"]["rows"] == 23


@pytest.mark.parametrize("state", ["running", "starting", "provider_blocked", "disk_reserve", "complete"])
def test_start_blocks_unsafe_or_duplicate_launch(monkeypatch, tmp_path, state):
    monkeypatch.setattr(c, "OUT", tmp_path)
    monkeypatch.setattr(c, "_available", lambda: True)
    @contextmanager
    def lock(*args, **kwargs):
        yield True
    monkeypatch.setattr(c, "_lock", lock)
    monkeypatch.setattr(c, "status", lambda: {"state": state})
    with pytest.raises(c.BackfillUnavailable, match=state):
        c.start()
    assert not list(tmp_path.glob("*.jsonl"))


def test_terminal_states(tmp_path):
    path = tmp_path / "market_priority.stdout.jsonl"
    path.write_text('{"event":"stopped","reason":"Provider returned HTTP 429; no further requests"}')
    assert c._latest_result(path, False, c.FLOOR)["state"] == "provider_blocked"
    path.write_text('{"event":"end","totals":[["inserted",9,10]],"day_scans":[["ok",969],["failed",31]]}')
    assert c._latest_result(path, False, c.FLOOR)["state"] == "incomplete"


def test_api_status_and_conflict(monkeypatch):
    app = FastAPI()
    app.include_router(data_admin.router, prefix="/data-admin")
    monkeypatch.setattr(c, "status", lambda: {"enabled": True, "state": "running"})
    def already_running():
        raise c.BackfillUnavailable("running")
    monkeypatch.setattr(c, "start", already_running)
    client = TestClient(app)
    assert client.get("/data-admin/tsetmc-intraday").json()["data"]["state"] == "running"
    assert client.post("/data-admin/tsetmc-intraday/start").status_code == 409


@pytest.mark.parametrize("failure", [
    {"event": "job_failed", "reason": "ConfigurationLimitExceeded"},
    {"event": "db_write_failed", "pg_sqlstate": "53400"},
])
def test_capacity_terminal_for_timestamped_resume_blocks_actual_app(monkeypatch, tmp_path, failure):
    monkeypatch.setattr(c, "OUT", tmp_path)
    monkeypatch.setattr(c, "_available", lambda: True)
    monkeypatch.setattr(c.shutil, "disk_usage", lambda _: SimpleNamespace(free=c.FLOOR))

    @contextmanager
    def lock(*args, **kwargs):
        yield True

    monkeypatch.setattr(c, "_lock", lock)
    def never_launch(*_args, **_kwargs):
        pytest.fail("configuration limit must hold without starting any worker")

    monkeypatch.setattr(c.subprocess, "Popen", never_launch)
    path = tmp_path / "market_priority_resume_20261209_050546.stdout.jsonl"
    path.write_text(chr(10).join(json.dumps(event) for event in [
        {"event": "start"},
        failure,
        {"event": "stopped", "reason": "stopped after repeated failures"},
    ]), encoding="utf-8")
    app = FastAPI()
    app.include_router(data_admin.router, prefix="/data-admin")
    client = TestClient(app)
    state = client.get("/data-admin/tsetmc-intraday").json()["data"]
    assert state["state"] == "database_blocked"
    assert state["provider_http"] is None
    result = client.post("/data-admin/tsetmc-intraday/start")
    assert result.status_code == 409
    assert result.json()["detail"] == "database_blocked"
    assert list(tmp_path.glob("*.stdout.jsonl")) == [path]


def test_repeated_provider_timeout_does_not_become_database_capacity(tmp_path):
    path = tmp_path / "market_priority_resume_20261209_050546.stdout.jsonl"
    path.write_text(chr(10).join(json.dumps(event) for event in [
        {"event": "job_failed", "reason": "TimeoutError"},
        {"event": "stopped", "reason": "stopped after repeated failures"},
    ]), encoding="utf-8")
    assert c._latest_result(path, False, c.FLOOR)["state"] == "interrupted"
