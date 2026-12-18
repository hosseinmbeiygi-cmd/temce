from datetime import datetime

from scripts.temce_public_download_supervisor_20261208 import allowed, daily_decision, intraday_decision

STAMP = "2026-12-08T12:00:00+00:00"
T = datetime.fromisoformat(STAMP).timestamp()


def test_stored_restrictions_and_cooldowns_survive_worker_restart():
    assert allowed({"manual_review": STAMP}, T + 10000) == "restricted"
    assert allowed({"pause_until": STAMP}, T - 1) == "source_cooldown"
    assert allowed({"pause_until": STAMP}, T + 1) is None


def test_daily_stale_worker_and_empty_result_do_not_launch():
    assert daily_decision([], None, T, 100) == "no_terminal"
    empty = {"event": "finished_batch", "utc": STAMP, "counts": {}}
    assert daily_decision([], empty, T + 1000, 100) == "no_verified_progress"
    complete = {**empty, "counts": {"official_days_valid": 101}}
    assert daily_decision([], complete, T + 1000, 0) == "queue_completion_check"
    assert daily_decision([], complete, T + 899, 100) == "batch_spacing"
    assert daily_decision([], complete, T + 1000, 100) == "resume"
    errors = [{"reason": "QueryCanceled"}] * 2
    assert daily_decision(errors, complete, T + 1200, 100) == "db_cooldown"


def test_access_limits_are_not_transport_retry():
    event = {"event": "stopped", "reason": "official_http_error", "utc": STAMP, "status": 429}
    assert daily_decision([], event, T + 7200, 100) == "restricted"
    event["status"] = 502
    assert daily_decision([], event, T + 1799, 100) == "wait_transient"
    assert daily_decision([], event, T + 1801, 100) == "resume_once"
    assert intraday_decision([], {"event": "stopped", "reason": "Provider returned HTTP 403", "utc": STAMP}, T + 3000) == "restricted"


def test_intraday_keeps_unresolved_end_and_timeout_distinct():
    incomplete = {"event": "end", "totals": [["failed", 12, 0]], "utc": STAMP}
    assert intraday_decision([], incomplete, T + 1800) == "end_with_gaps"
    timeout = {"event":"stopped", "utc":STAMP, "reason":"official HTTPS unavailable before HTTP response (TimeoutError); queue preserved"}
    assert intraday_decision([], timeout, T + 899) == "wait_transient"
    assert intraday_decision([], timeout, T + 900) == "resume_once"

