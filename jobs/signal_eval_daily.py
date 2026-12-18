"""Daily eval job (6.2) + fees/limit-bands (5.7). Reads prices from main DB, never brsapi."""
from __future__ import annotations

import contextlib
from datetime import UTC, datetime

# commission per market (round-trip fraction), configurable
FEES = {"stock":0.015,"fund":0.002,"gold":0.002,"usd":0.001,"option":0.01,"commodity":0.005}

def evaluate(
    signal: dict,
    bars: list[dict],
    halted_days: set | None = None,
    *,
    require_execution_status: bool = False,
) -> dict:
    """Evaluate OHLC outcomes without assuming an unproven fill.

    ``require_execution_status`` is enabled by production jobs.  Direct legacy
    callers may omit it for compatibility, but the persisted signal path is
    fail-closed when dated execution provenance is absent.
    """
    halted_days = halted_days or set()
    entry, direction = signal["entry"], signal["direction"]
    if require_execution_status:
        if not bars:
            return _deferred("no dated execution provenance")
        for bar in bars:
            status = bar.get("execution_status")
            if status not in {
                "tradable",
                "halted",
                "locked_buy_queue",
                "locked_sell_queue",
            }:
                return _deferred("execution status is unknown")

    hit_tp = hit_sl = False
    last_executable_close = None
    for i,b in enumerate(bars):
        if i in halted_days or b.get("execution_status") in {
            "halted", "locked_buy_queue", "locked_sell_queue",
        }:
            continue  # 5.7: locked -> cannot exit, keep pending
        last_executable_close = b["close"]
        if direction=="buy":
            target_hit = b["high"] >= signal["take_profit"]
            stop_hit = b["low"] <= signal["stop_loss"]
            # OHLC does not reveal the intrabar path.  If both levels were
            # touched, choose the stop so the evaluator never reports an
            # optimistic fill that the data cannot prove.
            if stop_hit:
                hit_sl=True
                px=signal["stop_loss"]
                break
            if target_hit:
                hit_tp=True
                px=signal["take_profit"]
                break
        elif direction=="sell":
            target_hit = b["low"] <= signal["take_profit"]
            stop_hit = b["high"] >= signal["stop_loss"]
            if stop_hit:
                hit_sl=True
                px=signal["stop_loss"]
                break
            if target_hit:
                hit_tp=True
                px=signal["take_profit"]
                break
    else:
        if require_execution_status and last_executable_close is None:
            return _deferred("all dated bars were non-fillable")
        # A halt or locked queue may still have a reported mark. That does
        # not make it an executable exit at expiry.
        px = last_executable_close if last_executable_close is not None else entry
    fee = FEES.get(signal.get("market","stock"),0.01)
    gross = (px-entry)/entry if direction=="buy" and entry else (entry-px)/entry if direction=="sell" and entry else 0.0
    net = gross - fee
    if hit_tp:
        status="hit_target"
        correct = direction in ("buy","sell")
    elif hit_sl:
        status="hit_stop"
        correct=False
    else:
        status="expired_neutral"
        correct = net>0
    return {"status":status,"actual_outcome_price":px,"actual_return_pct":round(net*100,4),
        "gross_return_pct":round(gross*100,4),"was_correct":correct,"checked_at":datetime.now(UTC)}


def _deferred(reason: str) -> dict:
    return {
        "status": "deferred_execution_data",
        "actual_outcome_price": None,
        "actual_return_pct": None,
        "gross_return_pct": None,
        "was_correct": None,
        "checked_at": None,
        "deferred_reason": reason,
    }

def notify_subscribers(session, signal_id: str, symbol: str, status: str, price: float) -> int:
    """Sync-safe: record the outcome for enabled signal-linked alerts (alerts.signal_id).

    Writes history rows + bumps counters. This path has NO delivery transport (the
    Telegram/Bale senders are async and cannot run against a sync session), so
    ``delivered`` is recorded as False — it must never claim a delivery that did not
    happen (audit F2, 2026-11-28). Real channel delivery for signal outcomes is not
    wired yet: neither ``run_daily`` nor ``SignalEvaluationJob`` invokes this path
    today (audit finding F17) — the history row is the in-platform record only.
    """
    try:
        from sqlalchemy import text as _text
        rows = session.execute(_text(
            "SELECT id, channels FROM alerts WHERE signal_id=:sid AND enabled IS NOT DISTINCT FROM true"),
            {"sid": signal_id}).fetchall()
        import datetime as _dt
        import uuid as _uuid
        for aid, _ch in rows:
            session.execute(_text(
                "INSERT INTO alert_history (id, alert_id, trigger_value, message, delivered)"
                " VALUES (:id,:aid,:px,:msg,:d)"),
                {"id": "alh" + _uuid.uuid4().hex[:21], "aid": aid, "px": price,
                 "msg": f"Signal {symbol} [{signal_id[:8]}]: {status} @ {price}", "d": False})
            session.execute(_text(
                "UPDATE alerts SET triggered_count=COALESCE(triggered_count,0)+1,"
                " last_triggered=:now WHERE id=:aid"),
                {"now": _dt.datetime.now(_dt.UTC).replace(tzinfo=None), "aid": aid})
        session.commit()
        return len(rows)
    except Exception:
        with contextlib.suppress(Exception):
            session.rollback()
        return 0

def run_daily(session, price_loader, now=None):
    from services.signal_store import pending_due, update_evaluation
    done=[]
    for row in pending_due(session, now):
        sig={"entry":row.entry,"take_profit":row.take_profit,"stop_loss":row.stop_loss,
             "direction":row.direction,"market":row.market}
        bars=price_loader(row.symbol, row.generated_at, row.eval_due_at)
        res=evaluate(sig,bars,require_execution_status=True)
        if res["status"] == "deferred_execution_data":
            done.append((row.id,res["status"],0))
            continue
        update_evaluation(session,row.id,**res)
        try:
            n = notify_subscribers(session, row.id, row.symbol, res["status"], res["actual_outcome_price"])
        except Exception:
            n = 0
        done.append((row.id,res["status"],n))
    return done
