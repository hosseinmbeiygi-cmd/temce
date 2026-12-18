from __future__ import annotations

"""Isolated schema-clone alert API probe; no external delivery or production access."""

import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PORT = 55457
DB = "temce_alert_api_isolated"
USR = "temce_alert_probe"
PG = Path(r"C:\Program Files\PostgreSQL\18\bin")
SCHEMA = ROOT / "artifacts/alert_rehearsal_20261208_1044/production_public_schema_only.dump"
TOC = ROOT / "artifacts/alert_rehearsal_20261208_1053/restore.list"


def log(state, **extra):
    print(json.dumps({"test": state, **extra}), flush=True)


def run_cli(args, output, env=None, timeout=100):
    subprocess.run([str(x) for x in args], check=True, cwd=ROOT, stdout=output, stderr=output,
                   stdin=subprocess.DEVNULL, env=env, timeout=timeout,
                   creationflags=subprocess.CREATE_NO_WINDOW)


@contextmanager
def connect(db, cfg, data):
    import psycopg2

    assert db in ("postgres", DB)
    cx = psycopg2.connect(host="127.0.0.1", port=PORT, dbname=db, user=USR, password=cfg,
                          connect_timeout=5, options="-c statement_timeout=10000 -c lock_timeout=3000")
    cx.autocommit = True
    try:
        with cx.cursor() as x:
            x.execute("select current_database(),inet_server_port(),current_setting('data_directory')")
            name, port, directory = x.fetchone()
            assert name == db and port == PORT and Path(directory).resolve() == data.resolve()
        yield cx
    finally:
        cx.close()


def runner():
    assert os.name == "nt" and SCHEMA.is_file() and TOC.is_file()
    assert "DB source" not in os.environ
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", PORT))
    out = ROOT / ("artifacts/alert_app_probe_20261208_" + secrets.token_hex(3))
    out.mkdir()
    data = out / "scratch_cluster"
    credential = secrets.token_hex(24)
    base = {k: v for k, v in os.environ.items() if not k.upper().startswith("PG")}
    copy_env = {**base, "PGPASSWORD": credential}
    app_env = {**base,
        "DATABASE_URL": f"postgresql+asyncpg://{USR}:{credential}@127.0.0.1:{PORT}/{DB}",
        "ENV": "test", "PRIVATE_MODE": "true", "REGISTRATION_OPEN": "false",
        "REDIS_URL": "redis://127.0.0.1:1/0", "SECRET_KEY": secrets.token_hex(32), "AUTH_DISABLED": "false",
        "GOLD_API_TOKEN_SALT": secrets.token_hex(24), "JOB_QUEUE_ENABLED": "false",
        "BRSAPI_ENABLED": "false", "BRSAPI_API_KEY": "", "TELEGRAM_BOT_TOKEN": "local-mock-telegram",
        "BALE_BOT_TOKEN": "local-mock-bale", "PYTHONDONTWRITEBYTECODE": "1",
        "TEMCE_ALERT_E2E_DATA": str(data),
    }
    log("scratch_created", path=str(out))
    with (out / "operations.log").open("x", encoding="utf-8") as output:
        password_file = out / "init.secret"
        try:
            password_file.write_text(credential + "\n", encoding="ascii")
            run_cli([PG/"initdb.exe", "-D", data, "--auth=scram-sha-256", "-U", USR,
                     "--pwfile", password_file, "-E", "UTF8", "--no-locale", "--no-sync"], output, base)
        finally:
            password_file.unlink(missing_ok=True)
        with (data/"postgresql.conf").open("a", encoding="ascii") as f:
            f.write(f"\nlisten_addresses='127.0.0.1'\nport={PORT}\nshared_preload_libraries='timescaledb'\n"
                    "timescaledb.max_background_workers=0\ntimescaledb.telemetry_level='off'\n")
        try:
            run_cli([PG/"pg_ctl.exe", "start", "-D", data, "-l", out/"postgres.log", "-w", "-t", "40"], output, base)
            with connect("postgres", credential, data) as c, c.cursor() as x:
                x.execute(f"CREATE DATABASE {DB} TEMPLATE template0")
            with connect(DB, credential, data) as c, c.cursor() as x:
                x.execute("CREATE EXTENSION timescaledb")
                x.execute("CREATE EXTENSION pg_trgm")
                x.execute("SELECT timescaledb_pre_restore()")
            run_cli([PG/"pg_restore.exe", "--host", "127.0.0.1", "--port", PORT, "--username", USR,
                     "--dbname", DB, "--no-password", "--exit-on-error", "--single-transaction",
                     "--no-owner", "--no-privileges", "--use-list", TOC, SCHEMA], output, copy_env)
            with connect(DB, credential, data) as c, c.cursor() as x:
                x.execute("SELECT timescaledb_post_restore()")
                x.execute("INSERT INTO alembic_version (version_num) VALUES ('0164')")
            run_cli([sys.executable, "-B", "scripts/run_private_migrations.py", "--confirm-private-migration"],
                    output, app_env, timeout=600)
            with connect(DB, credential, data) as c, c.cursor() as x:
                x.execute("SELECT version_num FROM alembic_version")
                assert x.fetchone()[0] == "0195_alert_null_scope_uniqueness"
            log("schema_cloned_and_migrated")
            with (out/"http_assertions.jsonl").open("x", encoding="utf-8") as http:
                run_cli([sys.executable, "-u", "-B", __file__, "--http"], http, app_env, timeout=600)
            log("end_to_end_passed", assertions=str(out/"http_assertions.jsonl"))
        finally:
            if (data/"postmaster.pid").exists():
                try:
                    run_cli([PG/"pg_ctl.exe", "stop", "-D", data, "-m", "fast", "-w", "-t", "120"], output, base,
                            timeout=125)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    log("scratch_shutdown_unconfirmed", path=str(data))


async def http_probe():
    from datetime import UTC, datetime

    import httpx
    from fastapi import FastAPI, Header, HTTPException
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    expected_directory = Path(os.environ["TEMCE_ALERT_E2E_DATA"]).resolve()
    assert expected_directory.parent.parent == (ROOT/"artifacts").resolve()
    assert re.fullmatch(r"alert_app_probe_20261208_[0-9a-f]{6}", expected_directory.parent.name)
    dsn = make_url(os.environ["DATABASE_URL"])
    assert (dsn.host, dsn.port, dsn.database, dsn.username) == ("127.0.0.1", PORT, DB, USR)
    from apps.api.endpoints import alert_monitors as routes
    from core.config import settings
    from integrations.notifications import bale_sender, telegram_sender
    from services.alert_engine import data, notifier, onboarding
    from services.alert_engine.settings import NotificationPrefs
    assert make_url(settings.database_url_async) == dsn
    assert settings.telegram_bot_token == "local-mock-telegram"
    assert settings.bale_bot_token == "local-mock-bale"

    eng = create_async_engine(dsn, connect_args={"timeout": 5, "command_timeout": 10})
    factory = async_sessionmaker(eng, expire_on_commit=False)
    actors = {"a": ("qa-owner", "qa-a"), "b": ("qa-owner", "qa-b"),
              "c": ("qa-other", "qa-a"), "legacy": ("qa-owner", None)}
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/alerts")

    async def guarded_session():
        async with factory() as session:
            ident = (await session.execute(text(
                "SELECT current_database(), inet_server_port(), current_setting('data_directory')"
            ))).one()
            assert ident[0] == DB and ident[1] == PORT and Path(ident[2]).resolve() == expected_directory
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def authenticated(x_fixture: str = Header()):
        if x_fixture not in actors:
            raise HTTPException(401)
        return {"sub": actors[x_fixture][0]}

    async def tenant(x_fixture: str = Header()):
        if x_fixture not in actors:
            raise HTTPException(401)
        return SimpleNamespace(tenant_id=actors[x_fixture][1])

    app.dependency_overrides[routes.get_db_session] = guarded_session
    app.dependency_overrides[routes.get_current_user] = authenticated
    app.dependency_overrides[routes.get_tenant_context] = tenant
    scheduled = []
    deliveries = []
    ticker = "\u0633\u06cc\u062f\u06a9\u0648"

    async def fixture_identity(session, symbol, now):
        return {"identified": symbol == ticker, "requested_symbol": symbol, "symbol": ticker,
                "ins_id": "37281199178613855", "isin": "IRO1CIDC0001", "name": "Fixture issuer",
                "category": "equity", "supported": True}

    async def fake_chat(session, user):
        assert user == "qa-owner"
        return "1000000001"

    class MockSender:
        def __init__(self, *, bot_token, chat_id, **kwargs):
            assert bot_token in ("local-mock-telegram", "local-mock-bale") and chat_id == "1000000001"
            self.channel = bot_token.removeprefix("local-mock-")

        async def send(self, text):
            assert text.strip()
            deliveries.append(self.channel)
            return SimpleNamespace(success=True, error=None, error_code=None)

    async def request(client, method, path, actor="a", **kwargs):
        res = await client.request(method, "/api/v1/alerts" + path, headers={"x-fixture": actor}, **kwargs)
        assert res.status_code == 200, (res.status_code, path)
        return res.json()

    try:
        with (patch.object(data, "resolve_identity", fixture_identity),
              patch.object(onboarding, "schedule_refresh_and_analyze", lambda *a, **kw: scheduled.append(a[0])),
              patch.object(notifier, "_chat_id_for", fake_chat),
              patch.object(notifier, "_bale_chat_id_for", fake_chat),
              patch.object(telegram_sender, "TelegramSender", MockSender),
              patch.object(bale_sender, "BaleSender", MockSender)):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://temce.test") as client:
                ids = {}
                for actor in ("a", "b", "legacy"):
                    result = await request(client, "POST", "/monitors", actor, json={"symbol": ticker})
                    assert result["success"] and result["data"]["created"]
                    ids[actor] = result["data"]["monitor"]["id"]
                    duplicate = await request(client, "POST", "/monitors", actor, json={"symbol": ticker})
                    assert duplicate["success"] and not duplicate["data"]["created"]
                    assert duplicate["data"]["monitor"]["id"] == ids[actor]
                    listing = await request(client, "GET", "/monitors", actor)
                    assert [r["id"] for r in listing["data"]["items"]] == [ids[actor]]
                assert len(set(ids.values())) == len(scheduled) == 3
                assert not (await request(client, "GET", "/monitors/" + ids["a"], "b"))["success"]
                assert not (await request(client, "GET", "/monitors/" + ids["a"], "c"))["success"]
                assert not (await request(client, "POST", "/monitors", json={"symbol": "QA-unknown"}))["success"]
                log("create_persist_list_dedupe_and_scope_passed", scopes=3)
                now = datetime.now(UTC)
                ids_notify = {}
                async for session in guarded_session():
                    for actor in ("a", "b", "legacy"):
                        user, scope = actors[actor]
                        fields = {"user_id": user, "tenant_id": scope, "severity": "informational",
                                  "event_type": "monitoring_started", "title": "QA fixture monitoring",
                                  "body": "scratch only", "dedupe_key": "assertion:monitor",
                                  "prefs": NotificationPrefs(), "now": now, "monitor_id": ids[actor], "symbol": ticker}
                        ids_notify[actor] = await notifier.notify(session, **fields)
                        assert ids_notify[actor] and await notifier.notify(session, **fields) is None
                for actor in ("a", "b", "legacy"):
                    results = await request(client, "GET", "/engine/notifications?unacknowledged_only=true", actor)
                    assert results["data"]["unacknowledged_count"] == 1
                    assert [r["id"] for r in results["data"]["items"]] == [ids_notify[actor]]
                foreign = await request(client, "POST", "/engine/notifications/ack", "b", json={"notification_id": ids_notify["a"]})
                assert foreign["data"]["acknowledged"] == 0
                ack = await request(client, "POST", "/engine/notifications/ack", "a", json={"notification_id": ids_notify["a"]})
                assert ack["data"]["acknowledged"] == 1
                unread = await request(client, "GET", "/engine/notifications?unacknowledged_only=true", "a")
                assert unread["data"]["unacknowledged_count"] == 0 and unread["data"]["items"] == []
                acknowledgement = await request(client, "GET", "/engine/notifications", "a")
                assert acknowledgement["data"]["items"][0]["acknowledged_at"] is not None
                log("notification_persistence_read_ack_scope_passed")
                for channel in ("telegram", "bale"):
                    dispatched = await request(client, "POST", "/engine/notifications/test-" + channel)
                    assert dispatched["success"], dispatched
                    assert dispatched["data"][channel]["state"] == "accepted"
                assert deliveries == ["telegram", "bale"]
                listing = await request(client, "GET", "/engine/notifications", "a")
                assert listing["data"]["unacknowledged_count"] == 2
                log("mock_telegram_bale_delivery_persisted", calls=deliveries)
    finally:
        await eng.dispose()


if __name__ == "__main__":
    if sys.argv[1:] == ["--http"]:
        asyncio.run(http_probe())
    else:
        assert not sys.argv[1:]
        runner()

