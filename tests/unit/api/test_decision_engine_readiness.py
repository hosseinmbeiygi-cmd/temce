"""Readiness is not a liveness check, and must not depend on real services."""

import asyncio
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import yaml
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import ProgrammingError

from apps.decision_engine import app as standalone
from core import database

_SECRET_MARKER = "private-test-connection-detail"


class _MissingSchema(Exception):
    sqlstate = "42P01"


class _FakeDB:
    def __init__(self, monkeypatch):
        self.mode = "startup_unavailable"
        self.statements: list[str] = []
        self.model_limits: list[int] = []
        self.open_probe_sessions = 0
        self.closed = False
        monkeypatch.setattr(database, "async_session_factory", None)
        monkeypatch.setattr(standalone.settings, "database_auto_create_tables", False)
        monkeypatch.setattr(standalone, "init_database", self.init)
        monkeypatch.setattr(standalone, "close_database", self.close)
        monkeypatch.setattr(standalone, "get_session", self.startup_session)

    async def init(self):
        if database.async_session_factory is not None:
            return
        if self.mode == "startup_unavailable":
            raise ConnectionError(_SECRET_MARKER)
        database.async_session_factory = self.probe_session

    async def close(self):
        self.closed = True
        database.async_session_factory = None

    async def startup_session(self):
        await self.init()
        yield self

    @asynccontextmanager
    async def probe_session(self):
        self.open_probe_sessions += 1
        try:
            yield self
        finally:
            self.open_probe_sessions -= 1

    async def execute(self, statement):
        sql = " ".join(str(statement).split())
        self.statements.append(sql)
        if "FROM decision_" in sql:
            self.model_limits.append(statement.compile().params.get("param_1"))
        if self.mode == "unreachable":
            raise ConnectionError(_SECRET_MARKER)
        if self.mode == "timeout":
            await asyncio.sleep(5)
        if self.mode == "missing_schema" and "FROM decision_results" in sql:
            raise ProgrammingError(sql, {}, _MissingSchema(_SECRET_MARKER))
        return SimpleNamespace(
            scalar_one=lambda: 1,
            scalar=lambda: 0,
            scalar_one_or_none=lambda: SimpleNamespace(
                version="test", id=1, data={}
            ),
        )


@asynccontextmanager
async def _running_app(monkeypatch):
    fake = _FakeDB(monkeypatch)
    app = standalone.create_app()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://fixture") as client,
    ):
        yield client, fake
    assert fake.closed


def _compose_probe() -> str:
    root = Path(__file__).resolve().parents[3]
    compose = yaml.safe_load((root / "docker-compose.decision-engine.yml").read_text(encoding="utf-8"))
    return " ".join(compose["services"]["decision-engine"]["healthcheck"]["test"])


async def test_liveness_compatible_but_ready_fails_after_startup_db_outage(monkeypatch, capsys):
    async with _running_app(monkeypatch) as (client, fake):
        live = await client.get("/health")
        assert live.status_code == 200
        assert live.json() == {"status": "ok", "service": "decision-engine"}

        configured_path = re.search(r"http://localhost:8003(/\w+)", _compose_probe()).group(1)
        ready = await client.get(configured_path)
        assert ready.status_code == 503
        assert ready.json() == {
            "status": "not_ready",
            "service": "decision-engine",
            "reason": "database_unavailable",
        }
        assert _SECRET_MARKER not in ready.text
        assert fake.open_probe_sessions == 0
    captured = capsys.readouterr()
    assert _SECRET_MARKER not in captured.out + captured.err


async def test_readiness_validates_the_primary_model_queries_and_recovers(monkeypatch):
    async with _running_app(monkeypatch) as (client, fake):
        fake.mode = "missing_schema"
        missing = await client.get("/ready")
        assert missing.status_code == 503
        assert missing.json()["reason"] == "schema_unavailable"
        assert _SECRET_MARKER not in missing.text
        assert fake.open_probe_sessions == 0

        fake.mode = "up"
        fake.statements.clear()
        fake.model_limits.clear()
        recovered = await client.get("/ready")
        assert recovered.status_code == 200
        assert recovered.headers["cache-control"] == "no-store"
        assert recovered.json() == {"status": "ok", "service": "decision-engine"}
        assert fake.statements[0] == "SELECT 1"
        assert all(sql.startswith("SELECT ") for sql in fake.statements)
        assert any("FROM decision_architectures" in sql for sql in fake.statements)
        assert any("FROM decision_results" in sql for sql in fake.statements)
        assert fake.model_limits == [0, 0]

        fake.mode = "unreachable"
        outage = await client.get("/ready")
        assert outage.status_code == 503
        assert outage.json()["reason"] == "database_unavailable"
        assert (await client.get("/health")).status_code == 200
        assert fake.open_probe_sessions == 0

        fake.mode = "up"
        assert (await client.get("/ready")).status_code == 200
        assert fake.open_probe_sessions == 0


async def test_probe_timeout_releases_session_and_returns_sanitized_503(monkeypatch):
    async with _running_app(monkeypatch) as (client, fake):
        monkeypatch.setattr(standalone, "_READY_TIMEOUT_SECONDS", 0.02, raising=False)
        fake.mode = "timeout"
        probe = await asyncio.wait_for(client.get("/ready"), timeout=1)
        assert probe.status_code == 503
        assert probe.json()["reason"] == "database_probe_timeout"
        assert fake.open_probe_sessions == 0

        fake.mode = "up"
        assert (await client.get("/ready")).status_code == 200


async def test_no_pool_probe_never_initializes_when_auto_create_is_enabled(monkeypatch):
    async with _running_app(monkeypatch) as (client, fake):
        monkeypatch.setattr(standalone.settings, "database_auto_create_tables", True)
        fake.mode = "up"
        probe = await client.get("/ready")
        assert probe.status_code == 503
        assert probe.json()["reason"] == "database_initialization_required"
        assert database.async_session_factory is None
        assert not fake.statements


def test_standalone_compose_targets_the_readiness_route():
    probe = _compose_probe()
    assert "http://localhost:8003/ready" in probe
    assert "http://localhost:8003/health" not in probe

