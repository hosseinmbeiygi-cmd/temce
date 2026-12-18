"""Regression tests for the 2026-12-11 safety pass.

These lock in fixes for defects that were found by running the platform's own
analyzers against the live database, not by reading code:

1. Gold-desk kill switch reported ``NORMAL`` when it had no inputs at all, so a
   data blackout read as an all-clear and the signal engine could still emit BUY.
2. ``gdesk_`` scoped keys had a 365-day TTL and no revocation path whatsoever.
3. ``Tier.daily_quota`` was declared on every tier and read by nothing.
4. Revocation skips were logged at debug level and uncounted, so a silently
   bypassed security control was invisible.
5. ``jobs/signal_generation.py`` declared a second ``SignalGenerationJob`` — a
   no-op returning ``Result.ok({"signals": []})`` — while ``JobRegistry`` keys by
   class name and overwrote without warning.
6. The currency service substituted fixture prices for live ones with no flag,
   including ``official_cbi`` which feeds the bubble index and kill switch.
7. ``SignalEvaluationJob`` raised ``UndefinedColumn`` on ``quotes.execution_status``
   (missing until migration 0178) for every signal, swallowed it per-row, and
   returned success.

All tests are offline: no database, no network, no Redis.
"""

from __future__ import annotations

import asyncio

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# 1 + 2. Kill switch fail-open
# ─────────────────────────────────────────────────────────────────────────────

def test_kill_switch_without_any_input_is_not_normal():
    from src.gold_desk.antigravity.kill_switch import evaluate_kill_switch

    status = evaluate_kill_switch()
    assert status.status == "UNKNOWN"
    assert status.inputs_missing is True


def test_kill_switch_normal_only_when_a_breaker_was_actually_evaluated():
    from src.gold_desk.antigravity.kill_switch import evaluate_kill_switch

    status = evaluate_kill_switch(ounce_change_2h_pct=0.4, usd_change_2h_pct=-0.2)
    assert status.status == "NORMAL"
    assert status.inputs_missing is False


def test_kill_switch_still_triggers_on_a_real_move():
    from src.gold_desk.antigravity.kill_switch import evaluate_kill_switch

    assert evaluate_kill_switch(ounce_change_2h_pct=7.5).status == "ACTIVE"
    assert evaluate_kill_switch(market_frozen=True).status == "ACTIVE"


def test_kill_switch_news_keyword_still_warns():
    from src.gold_desk.antigravity.kill_switch import evaluate_kill_switch

    status = evaluate_kill_switch(
        ounce_change_2h_pct=0.1, news_texts=["گزارش: تنش نظامی در منطقه"]
    )
    assert status.status == "WARNING"


@pytest.mark.parametrize("kill_status", ["UNKNOWN", "ACTIVE"])
def test_signal_engine_does_not_open_a_long_on_unusable_kill_switch(kill_status):
    from src.gold_desk.antigravity.signal_engine import _decide_action

    # ACTIVE must close, UNKNOWN must not open; only NORMAL may buy.
    action = _decide_action("BUY", "BUY", kill_status)
    assert action in {"CLOSE", "HOLD"}
    assert action != "BUY"


def test_signal_engine_still_buys_when_breaker_is_genuinely_clear():
    from src.gold_desk.antigravity.signal_engine import _decide_action

    assert _decide_action("BUY", "BUY", "NORMAL") == "BUY"


# ─────────────────────────────────────────────────────────────────────────────
# 3. gdesk scoped-token revocation
# ─────────────────────────────────────────────────────────────────────────────

def test_scoped_token_can_be_revoked_and_stops_verifying():
    from core.security import saas

    token = saas.create_scoped_token("pro", ["gold:read"], "ops", token_id="REGRESSION1")
    assert saas.verify_scoped_token(token).token_id == "REGRESSION1"

    assert saas.revoke_scoped_token("REGRESSION1") is True
    # Idempotent: a second revoke reports "already revoked".
    assert saas.revoke_scoped_token("REGRESSION1") is False

    with pytest.raises(saas.ScopedTokenError, match="revoked"):
        saas.verify_scoped_token(token)

    assert saas.is_scoped_token_revoked("REGRESSION1")
    assert "REGRESSION1" in saas.revoked_scoped_token_ids()


def test_revocation_is_scoped_to_one_token_id():
    from core.security import saas

    saas.clear_scoped_token_revocations()
    a = saas.create_scoped_token("pro", ["gold:read"], "ops", token_id="KEEP_ME")
    b = saas.create_scoped_token("pro", ["gold:read"], "ops", token_id="DROP_ME")
    assert saas.revoke_scoped_token("DROP_ME")
    assert saas.verify_scoped_token(a).token_id == "KEEP_ME"
    with pytest.raises(saas.ScopedTokenError):
        saas.verify_scoped_token(b)
    saas.clear_scoped_token_revocations()
    assert saas.verify_scoped_token(b).token_id == "DROP_ME"


def test_revoke_scoped_token_rejects_blank_id():
    from core.security import saas

    assert saas.revoke_scoped_token("") is False
    assert saas.revoke_scoped_token("   ") is False


# ─────────────────────────────────────────────────────────────────────────────
# 4. daily_quota is actually enforced
# ─────────────────────────────────────────────────────────────────────────────

def test_daily_quota_caps_a_metered_tier():
    from core.security.saas import TIERS, TieredTokenBucketLimiter

    free = TIERS["free"]
    assert free.daily_quota > 0
    limiter = TieredTokenBucketLimiter()
    granted = 0
    # Refill exactly one token per step so the token bucket is never the limiter;
    # the daily cap has to be what stops us.
    for _ in range(free.daily_quota + 250):
        if limiter.allow("user:quota-probe", free):
            granted += 1
        limiter.advance_time(free.refill_seconds)
    assert granted == free.daily_quota
    assert limiter.daily_remaining("user:quota-probe", free) == 0


def test_zero_daily_quota_means_unlimited():
    from core.security.saas import TIERS, TieredTokenBucketLimiter

    inst = TIERS["institutional"]
    assert inst.daily_quota == 0
    limiter = TieredTokenBucketLimiter()
    assert limiter.daily_remaining("key:unmetered", inst) is None
    for _ in range(40):
        limiter.allow("key:unmetered", inst)
        limiter.advance_time(inst.refill_seconds)
    assert limiter.daily_remaining("key:unmetered", inst) is None


def test_daily_counter_resets_after_a_day():
    from core.security.saas import TIERS, TieredTokenBucketLimiter

    free = TIERS["free"]
    limiter = TieredTokenBucketLimiter()
    for _ in range(free.daily_quota):
        limiter.allow("user:rollover", free)
        limiter.advance_time(free.refill_seconds)
    assert limiter.allow("user:rollover", free) is False
    limiter.advance_time(86_401)
    assert limiter.daily_remaining("user:rollover", free) == free.daily_quota


# ─────────────────────────────────────────────────────────────────────────────
# 5. Revocation skips are observable
# ─────────────────────────────────────────────────────────────────────────────

def test_revocation_skip_counter_exists_and_increments_when_redis_is_down(monkeypatch):
    import core.cache as core_cache
    from core.security import tokens

    class _Disconnected:
        is_connected = False

        async def get(self, key):  # pragma: no cover - must not be reached
            raise AssertionError("must not query a disconnected cache")

    monkeypatch.setattr(core_cache, "get_cache", lambda: _Disconnected())
    before = tokens.REVOCATION_SKIPS["redis_unavailable"]

    assert asyncio.run(tokens.is_token_revoked("jti-probe")) is False

    # The counter is the point: revocation stays fail-open for availability, but
    # an operator can now see and alert on the window opening.
    assert tokens.REVOCATION_SKIPS["redis_unavailable"] == before + 1


def test_revocation_counts_errors_separately(monkeypatch):
    import core.cache as core_cache
    from core.security import tokens

    class _Broken:
        is_connected = True

        async def get(self, key):
            raise RuntimeError("transport blew up")

    monkeypatch.setattr(core_cache, "get_cache", lambda: _Broken())
    before = tokens.REVOCATION_SKIPS["error"]

    assert asyncio.run(tokens.is_token_revoked("jti-error")) is False
    assert tokens.REVOCATION_SKIPS["error"] == before + 1


# ─────────────────────────────────────────────────────────────────────────────
# 6. Duplicate job-class name hazard
# ─────────────────────────────────────────────────────────────────────────────

def test_dead_stub_no_longer_declares_a_colliding_job_class():
    import jobs.signal_generation as stub

    assert not hasattr(stub, "SignalGenerationJob")


def test_real_signal_generation_job_is_the_importable_one():
    from jobs.definitions.signal_jobs import SignalGenerationJob as Real

    assert Real.__module__ == "jobs.definitions.signal_jobs"


def test_registry_loudly_reports_a_name_collision():
    from unittest.mock import patch

    from jobs.base_job import BaseJob
    from jobs.job_registry import JobRegistry

    class Colliding(BaseJob):
        async def execute(self, context):  # pragma: no cover
            raise NotImplementedError

    Another = type("Colliding", (BaseJob,), {"execute": Colliding.execute})

    registry = JobRegistry()
    # Patch the registry's bound logger rather than relying on structlog's
    # process-global capture configuration.  Other unit modules legitimately
    # reconfigure structlog, so capture_logs() made this regression test order
    # dependent even though the production collision event was emitted.
    with patch("jobs.job_registry.logger.error") as log_error:
        registry.register(Colliding)
        registry.register(Another)

    assert log_error.called, "a silent overwrite is exactly the bug being prevented"
    assert "collision" in str(log_error.call_args.args[0]).lower()
    # Last registration still wins (documented behaviour), but it is now visible.
    assert registry.get("Colliding") is Another


# ─────────────────────────────────────────────────────────────────────────────
# 7. Currency fixture prices are tagged, never presented as live
# ─────────────────────────────────────────────────────────────────────────────

def test_fixture_collector_marks_every_venue_degraded():
    from apps.currency_service.services.collector import FixtureCollector

    snap = asyncio.run(FixtureCollector().fetch())
    assert snap.degraded_venues == ("free", "usdt", "nima", "official_cbi")
    assert snap.free.is_live is False
    assert snap.usdt.is_live is False
    assert snap.nima.is_live is False


def test_overview_payload_exposes_liveness_so_consumers_cannot_be_fooled():
    from apps.currency_service.endpoints.overview import _serialize_snapshot
    from apps.currency_service.services.collector import FixtureCollector

    payload = _serialize_snapshot(asyncio.run(FixtureCollector().fetch()))
    assert payload["degraded_venues"] == ["free", "usdt", "nima", "official_cbi"]
    for venue in ("free", "usdt", "nima"):
        assert payload[venue]["is_live"] is False


def test_live_collector_tags_only_the_venues_that_fell_back(monkeypatch):
    import apps.currency_service.infra.collectors as collectors
    from apps.currency_service.domain.entities import RatePair

    async def _free_ok(client):
        return RatePair("free", "tgju (زنده)", 100, 101, 0.5, is_live=True)

    async def _usdt_down(client):
        return None

    monkeypatch.setattr(collectors, "fetch_tgju_dollar", _free_ok)
    monkeypatch.setattr(collectors, "fetch_nobitex_usdt", _usdt_down)

    snap = asyncio.run(collectors.LiveCollector().fetch())
    assert snap.free.is_live is True
    assert snap.usdt.is_live is False
    # usdt fell back; nima/official_cbi have no live source at all.
    assert set(snap.degraded_venues) == {"usdt", "nima", "official_cbi"}


# ─────────────────────────────────────────────────────────────────────────────
# 8. SignalEvaluationJob must fail, not fake success, on an un-migrated schema
# ─────────────────────────────────────────────────────────────────────────────

class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeSession:
    """Minimal async-session stand-in returning a caller-chosen column set."""

    def __init__(self, columns):
        self._columns = columns

    async def execute(self, statement, params=None):
        return _FakeResult([(c,) for c in self._columns])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _make_factory(columns):
    def factory():
        return _FakeSession(columns)

    return factory


def test_evaluation_job_refuses_success_when_execution_status_is_missing(monkeypatch):
    import core.database as db
    from jobs.definitions import signal_jobs as sj

    # quotes as it exists on the live 0164 database: no execution_status.
    monkeypatch.setattr(
        db,
        "async_session_factory",
        _make_factory(["price_max", "price_min", "price_close"]),
    )
    job = sj.SignalEvaluationJob(name="SignalEvaluationJob")
    result = asyncio.run(job.execute(None))

    assert getattr(result, "success", True) is False
    message = str(getattr(result, "error", "") or getattr(result, "message", ""))
    assert "execution_status" in message
    assert "0178" in message


def test_evaluation_job_still_reports_no_database_honestly(monkeypatch):
    import core.database as db
    from jobs.definitions import signal_jobs as sj

    monkeypatch.setattr(db, "async_session_factory", None)
    job = sj.SignalEvaluationJob(name="SignalEvaluationJob")
    result = asyncio.run(job.execute(None))
    assert getattr(result, "success", True) is False


# ─────────────────────────────────────────────────────────────────────────────
# 9. Tabdeal live passthroughs are admin-gated and refuse to run keyless
# ─────────────────────────────────────────────────────────────────────────────

def test_tabdeal_live_routes_are_admin_gated():
    import inspect

    from apps.api.endpoints import tabdeal

    gated = 0
    for name, fn in vars(tabdeal).items():
        if not name.startswith("live_tabdeal_"):
            continue
        defaults = inspect.signature(fn).parameters
        assert "_admin" in defaults, f"{name} lost its admin gate"
        assert defaults["_admin"].default is not inspect.Parameter.empty
        gated += 1
    assert gated == 6, f"expected 6 live routes, found {gated}"


def test_tabdeal_client_refuses_when_credentials_are_absent():
    """On this deployment TABDEAL_* is unset, so the guard must trip.

    Asserting on the real settings object is deliberate: it proves the live
    configuration cannot hand out a keyless client that would issue unsigned
    requests and return an empty-looking 401 the caller cannot distinguish from
    an genuinely empty account.
    """
    from apps.api.endpoints import tabdeal

    has_key = bool(getattr(tabdeal.settings, "tabdeal_api_key", ""))
    has_secret = bool(getattr(tabdeal.settings, "tabdeal_api_secret", ""))
    if has_key and has_secret:
        pytest.skip("operator credentials configured; keyless guard not applicable here")
    with pytest.raises(RuntimeError, match="not configured"):
        tabdeal._get_client()
