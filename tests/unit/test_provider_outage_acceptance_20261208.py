"""Controlled outage drills; no real provider, DB, or delivery connection."""

import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from brsapi import client as brs_client
from brsapi.rate_limiter import RateLimitExhaustedError
from scripts import backfill_codal_public_archive as codal
from scripts import backfill_tsetmc_intraday_gaps as ticks
from services import focus_official_provider as provider
from services.alert_engine import data
from services.alert_engine.focus import pack_datasets
from services.alert_engine.settings import FreshnessPolicy

D6, D7 = date(2026, 12, 6), date(2026, 12, 7)
NOW = datetime(2026, 12, 7, 7, tzinfo=UTC)
CODE, SYMBOL = "37281199178613855", "SIDCO"


def drop_tsetmc(monkeypatch):
    calls = []
    original = httpx.AsyncClient

    def unreachable(req):
        calls.append(req.url.host)
        raise httpx.ConnectTimeout("offline drill", request=req)

    monkeypatch.setattr(
        provider.httpx, "AsyncClient",
        lambda **kwargs: original(transport=httpx.MockTransport(unreachable), **kwargs),
    )
    return calls


def backup_row(**updates):
    return {
        "insCode": CODE, "symbol": SYMBOL, "date": "1405/09/16", "time": "12:30:00",
        "tno": 11, "tvol": 1234, "tval": 124634, "pf": 101, "pmin": 99,
        "pmax": 103, "pc": 101, "pl": 102, "py": 100, **updates,
    }


@pytest.mark.parametrize("variant", ("valid", "stale", "wrong_id", "zero_placeholder"))
@pytest.mark.asyncio
async def test_tsetmc_connect_timeout_uses_only_verified_current_daily_fallback(monkeypatch, variant):
    calls = drop_tsetmc(monkeypatch)
    past = backup_row(date="1405/09/15")
    rows = {
        "valid": [backup_row(), past],
        "stale": [past],
        "wrong_id": [backup_row(insCode=CODE[:-1] + "6")],
        "zero_placeholder": [backup_row(tno=0, tvol=0, tval=0), past],
    }[variant]
    client = SimpleNamespace(fetch=AsyncMock(return_value=SimpleNamespace(
        success=True, value=SimpleNamespace(data=rows),
    )))
    adapter = provider.FocusOfficialProvider(fallback=provider.brsapi_daily_fallback(client))

    if variant == "valid":
        batch = await adapter.daily(CODE, SYMBOL, D6, D7, D7)
        assert batch.provider == "brsapi"
        assert batch.primary_failure == "official_connection_failed"
        assert batch.latest_session == D7
        assert all((bar.ins_code, bar.symbol) == (CODE, SYMBOL) for bar in batch.bars)
    else:
        code = "provider_identity_mismatch" if variant == "wrong_id" else "provider_history_stale"
        with pytest.raises(provider.FocusProviderError, match=f"^{code}$"):
            await adapter.daily(CODE, SYMBOL, D6, D7, D7)
    assert calls == ["cdn.tsetmc.com"]
    assert client.fetch.await_args.kwargs["params"] == {"l18": SYMBOL, "type": "0"}


@pytest.mark.parametrize("mode", ("disabled", "quota_exhausted"))
@pytest.mark.asyncio
async def test_tsetmc_timeout_does_not_bypass_real_brsapi_client_gates(monkeypatch, mode):
    drop_tsetmc(monkeypatch)
    monkeypatch.setattr(brs_client.brsapi_settings, "enabled", mode != "disabled")
    monkeypatch.setattr(brs_client.brsapi_settings, "fail_fast_on_daily_exhausted", True)
    client = object.__new__(brs_client.BrsApiClient)
    client._client = object()
    client._base_url = "https://example.invalid"
    client._build_params = MagicMock(return_value={})
    client._governor = SimpleNamespace(check_allowed=AsyncMock(side_effect=RateLimitExhaustedError("quota")))
    client._do_fetch = AsyncMock(side_effect=AssertionError("outbound request not allowed"))
    adapter = provider.FocusOfficialProvider(fallback=provider.brsapi_daily_fallback(client))
    with pytest.raises(provider.FocusProviderError, match="^backup_unavailable$"):
        await adapter.daily(CODE, SYMBOL, D6, D7, D7)
    assert client._governor.check_allowed.await_count == int(mode == "quota_exhausted")
    client._do_fetch.assert_not_awaited()


@pytest.mark.parametrize(
    ("stored", "expected", "shown"),
    [(None, "unavailable", "unavailable"), ([], "missing", "unavailable"),
     ([{"published_jalali": "1404/04/01", "title": "archived notice"}], "unverified", "unverified")],
)
@pytest.mark.asyncio
async def test_cached_codal_disclosures_do_not_mean_live_provider_health(monkeypatch, stored, expected, shown):
    snapshot = {"fetched_at": NOW - timedelta(days=8), "temce_provider": "tsetmc"}
    monkeypatch.setattr(data, "load_data_gap_state", AsyncMock(return_value=None))
    monkeypatch.setattr(data, "load_snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(data.analytics, "validate_quote", lambda snap: [])
    monkeypatch.setattr(data, "load_closes", AsyncMock(return_value=([], None)))
    monkeypatch.setattr(data, "load_disclosures", AsyncMock(return_value=stored))
    result = await data.collect(None, {"symbol": SYMBOL, "modules": []}, FreshnessPolicy(), NOW, True)
    assert result["disclosures"] == stored
    assert result["coverage"]["disclosures"]["status"] == expected
    assert result["coverage"]["quote"]["status"] == "stale"
    packed = pack_datasets(result, now=NOW, expires=False)
    assert packed["quote"]["state"] == "stale" and packed["quote"]["source"] == "tsetmc"
    assert packed["disclosures"]["state"] == shown


def _codal_page(number):
    return json.dumps({
        "Total": 65, "Page": 4, "IsAttacker": False,
        "Letters": [{"TracingNo": i, "PublishDateTime": "1405/09/15 10:00:00", "Title": "fixture"}
                    for i in range((number - 1) * 20 + 1, min(65, number * 20) + 1)],
    }).encode()


def test_codal_timeout_defers_fetch_and_resumes_between_verified_pages():
    with codal.connect(":memory:") as db:
        seen = []

        def interrupted(_first, _last, page):
            seen.append(page)
            if page == 4:
                raise TimeoutError("no reply")
            return _codal_page(page)

        with pytest.raises(codal.StopArchive, match="network error"):
            codal.scan_window(db, D6, D6, fetch_page=codal.guarded_fetch(
                db, fetch_page=interrupted, now=lambda: NOW,
            ), resume=True)
        assert seen == [1, 2, 3, 4]
        assert db.execute("select page from raw_pages order by page").fetchall() == [(1,), (2,), (3,)]
        assert db.execute("select count(*) from windows").fetchone() == (0,)

        def recovered(_first, _last, page):
            seen.append(page)
            return _codal_page(page)

        seen.clear()
        with pytest.raises(codal.StopArchive, match="cooldown"):
            codal.scan_window(db, D6, D6, fetch_page=codal.guarded_fetch(
                db, fetch_page=recovered, now=lambda: NOW + timedelta(seconds=60),
            ), resume=True)
        assert not seen
        codal.scan_window(db, D6, D6, fetch_page=codal.guarded_fetch(
            db, fetch_page=recovered, now=lambda: NOW + timedelta(minutes=16),
        ), resume=True)
        assert seen == [1, 3, 4]
        assert db.execute("select count(*) from disclosures").fetchone() == (65,)
        assert db.execute("select count(*) from windows").fetchone() == (1,)


def test_trade_transport_stop_preserves_queue_and_retries_failed_sessions_after_pending(monkeypatch):
    history = []
    with sqlite3.connect(":memory:") as db, monkeypatch.context() as init:
        init.setattr(ticks, "run_locked", lambda mode, state: None)
        ticks.run_with_ledger("run-all", db)

    conn = MagicMock()
    monkeypatch.setattr(ticks, "db_connect", lambda: conn)
    monkeypatch.setattr(ticks, "note", lambda *a, **kw: None)
    cur = conn.cursor.return_value.__enter__.return_value
    cur.__iter__.return_value = iter([])
    db.executemany("INSERT INTO meta VALUES(?,?)", [
        ("sessions", json.dumps([str(D7), str(D6)])), ("priority_first_batch_done", "yes"),
    ])
    db.execute("insert into priority_rank values ('1',1,50)")
    db.executemany("insert into day_scan_all values(?,?,?)", [(str(D7), "ok", "{}"), (str(D6), "failed", "timeout")])
    db.executemany("insert into official_symbols values (?,?,?,?,?)",
                   [(str(D7), key, SYMBOL, "issuer", "eligible") for key in "1234"])
    db.executemany("insert into jobs (d,i,sym,aliases,count,volume,status) values (?,?,?,?,?,?,?)", [
        (str(D7), key, SYMBOL, json.dumps([SYMBOL]), 10, 100, state)
        for key, state in [("1", "queued"), ("2", "queued"), ("3", "failed"), ("4", "inserted")]
    ])
    db.commit()

    def interrupted(conn, day, key, *_rest):
        history.append((day, key))
        if key == "2":
            raise ticks.StopRun("transport timeout")
        return "inserted", 10, "fixture"

    def recovered(conn, day, key, *_rest):
        history.append((day, key))
        return "inserted", 10, "fixture"

    monkeypatch.setattr(ticks, "market_day", lambda day: {"5": (SYMBOL, "issuer", 10, 100)} if day == D6 else {})
    monkeypatch.setattr(ticks, "process", interrupted)
    with pytest.raises(ticks.StopRun, match="transport timeout"):
        ticks.run_with_ledger("run-all", db)
    assert history == [(str(D7), "1"), (str(D7), "2")]
    assert db.execute("select i,status from jobs order by i").fetchall() == [
        ("1", "inserted"), ("2", "queued"), ("3", "failed"), ("4", "inserted"),
    ]
    history.clear()
    monkeypatch.setattr(ticks, "process", recovered)
    assert ticks.run_with_ledger("run-all", db) == 0
    assert history == [(str(D7), "2"), (str(D6), "5"), (str(D7), "3")]
    assert db.execute("select d,status from day_scan_all order by d").fetchall() == [
        (str(D6), "ok"), (str(D7), "ok"),
    ]
    assert db.execute("select count(*) from jobs where status='inserted'").fetchone() == (5,)



@pytest.mark.parametrize(("seconds", "state"), ((299, "fresh"), (301, "stale")))
def test_cached_live_quote_ages_independently_of_recommendation_expiry(seconds, state):
    stamp = (NOW - timedelta(seconds=seconds)).isoformat()
    report = {"coverage": {"quote": {"status": "valid", "as_of": stamp, "provider": "tsetmc"}}}
    assert pack_datasets(report, now=NOW, expires=False)["quote"] == {
        "state": state, "as_of": stamp, "source": "tsetmc",
    }
