from __future__ import annotations

import asyncio

from core.config import settings
from core.logging import get_logger
from jobs.base_job import BaseJob
from jobs.job_context import JobContext
from jobs.job_result import JobResult

logger = get_logger(__name__)


class SignalGenerationJob(BaseJob):
    async def execute(self, context: JobContext) -> JobResult:
        """Generate and persist the live multi-timeframe signal snapshot.

        This job is deliberately gated separately from market-data ingestion:
        pre-open data may be stored for analysis, but it must not produce a
        released trading decision.  The orchestrator persists only confirmed,
        release-grade directional signals and keeps all timeframe variants in
        its outcome ledger.
        """
        # Do not apply one global TSE equity clock here.  The ``stock``
        # universe also contains ETFs/funds, some of which trade after the
        # ordinary 09:00–12:30 equity session.  The orchestrator resolves the
        # session profile per instrument and fails closed only for that
        # instrument; the job itself must still run the mixed universe.

        try:
            from services.multi_market_signal_engine import MultiMarketSignalEngine
            from services.quant_signal_orchestrator import QuantSignalOrchestrator

            report = await asyncio.wait_for(
                QuantSignalOrchestrator().generate(
                    market_filter=context.get_param("market", "all"),
                    timeframe_filter="all",
                    signal_filter=context.get_param("signal", "all"),
                    min_strength=float(context.get_param("min_strength", 0.0)),
                    min_confidence=float(context.get_param("min_confidence", 0.0)),
                    limit=int(context.get_param("limit", 200)),
                    use_ml=bool(context.get_param("use_ml", True)),
                    use_voting=bool(context.get_param("use_voting", True)),
                    use_confidence_calibration=bool(
                        context.get_param("use_confidence_calibration", True)
                    ),
                ),
                timeout=float(settings.signal_generation_timeout_seconds),
            )
            signals = list(getattr(report, "signals", []) or [])
            observed_timeframes = {
                s.timeframe for s in signals if getattr(s, "timeframe", None)
            }
            supported_timeframes = (
                *MultiMarketSignalEngine.INTRADAY_TIMEFRAMES,
                *MultiMarketSignalEngine.TIMEFRAMES,
            )
            timeframe_set = [
                timeframe
                for timeframe in supported_timeframes
                if timeframe in observed_timeframes
            ]
            buy_count = sum(1 for s in signals if getattr(s, "direction", "") == "buy")
            sell_count = sum(1 for s in signals if getattr(s, "direction", "") == "sell")
            hold_count = sum(
                1 for s in signals if getattr(s, "direction", "") in {"hold", "wait"}
            )
            return JobResult.success_result(
                job_name=self.name,
                data={
                    "generated": len(signals),
                    "buy_count": buy_count,
                    "sell_count": sell_count,
                    "hold_count": hold_count,
                    "timeframes": timeframe_set,
                    "reports": getattr(report, "generation_reports", []),
                    "generated_at": getattr(report, "generated_at", ""),
                },
            )
        except TimeoutError:
            timeout_seconds = float(settings.signal_generation_timeout_seconds)
            message = f"signal generation timed out after {timeout_seconds:.1f}s"
            logger.error(message)
            return JobResult.failure(message, job_name=self.name)
        except Exception as exc:  # noqa: BLE001 — scheduler must remain alive
            logger.exception("SignalGenerationJob failed")
            return JobResult.failure(str(exc), job_name=self.name)


class SignalEvaluationJob(BaseJob):
    """Nightly TP/SL evaluation for signals whose evaluation window has closed.

    Audit F17 (2026-11-28): this job existed as a stub that only counted signal ids —
    the real ``jobs.signal_eval_daily.run_daily`` path (sync session) had no production
    caller, so signal-linked alert subscribers were never evaluated or recorded. This
    implementation is async-native and reuses the pure ``evaluate()`` contract:

    * pending signals with ``eval_due_at <= now`` are evaluated against daily bars
      from ``quotes`` (high/low/close per session — one row per symbol per day);
    * the result fields are written back on the signal (``status`` flips off
      ``pending``, so a rerun never re-evaluates or re-notifies);
    * each failing signal is isolated in its own SAVEPOINT — one bad row never
      aborts the pass;
    * signal-linked enabled alerts get an ``alert_history`` row; explicitly
      enabled delivery channels get a deduplicated outbox row in the same commit.
      The per-channel notifier worker sends later; evaluation itself never sends.

    Bars without dated execution provenance remain pending; a queue-locked or
    halted bar is never treated as a fillable bar.
    """

    async def execute(self, context: JobContext) -> JobResult:
        import json
        from dataclasses import replace
        from datetime import UTC, datetime

        from sqlalchemy import select, text

        from core.database import async_session_factory
        from core.ids import new_id
        from jobs.signal_eval_daily import evaluate
        from models.alert import AlertHistoryModel, AlertModel
        from models.signal import SignalModel
        from services.alert_engine import notifier
        from services.alert_service import quarantine_reason

        if async_session_factory is None:
            return JobResult.failure("Database not available", job_name=self._name)

        # Schema precondition. ``_load_bars`` reads ``quotes.execution_status``,
        # which only exists from migration 0178 onward. On a database that has
        # not been upgraded, every single signal raised UndefinedColumn inside its
        # SAVEPOINT, the per-row ``except`` swallowed it, and the job still
        # returned success — so the platform reported a healthy nightly
        # evaluation while evaluating nothing at all. Fail loudly instead.
        required_quote_columns = ("price_max", "price_min", "price_close", "execution_status")
        try:
            async with async_session_factory() as probe:
                found = {
                    str(row[0])
                    for row in (
                        await probe.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = current_schema() AND table_name = 'quotes'"
                            )
                        )
                    ).fetchall()
                }
        except Exception as exc:  # noqa: BLE001 — precondition check must not crash the scheduler
            logger.exception("SignalEvaluationJob: schema probe failed")
            return JobResult.failure(f"schema probe failed: {exc}", job_name=self._name)
        missing = [c for c in required_quote_columns if c not in found]
        if missing:
            return JobResult.failure(
                "quotes is missing required column(s) "
                f"{missing}; run 'alembic upgrade head' (execution_status arrives in "
                "migration 0178_quote_execution_provenance). Refusing to report success "
                "while no signal can be evaluated.",
                job_name=self._name,
            )

        now = datetime.now(UTC)
        now_db = now.replace(tzinfo=None)  # signals and alert_history use naive UTC columns
        evaluated: list[dict] = []
        notified = 0
        outbox_enqueued = 0
        deferred = 0
        errors = 0
        try:
            async with async_session_factory() as session:
                pending = (await session.execute(
                    select(SignalModel).where(
                        SignalModel.status == "pending", SignalModel.eval_due_at <= now_db)
                    .order_by(SignalModel.eval_due_at, SignalModel.id).with_for_update(skip_locked=True)
                )).scalars().all()
                for row in pending:
                    try:
                        signal_notifications = 0
                        signal_enqueued = 0
                        async with session.begin_nested():
                            bars = await self._load_bars(session, row.symbol, row.generated_at, row.eval_due_at)
                            result = evaluate({
                                "entry": row.entry, "take_profit": row.take_profit,
                                "stop_loss": row.stop_loss, "direction": row.direction,
                                "market": row.market,
                            }, bars, require_execution_status=True)
                            if result["status"] == "deferred_execution_data":
                                deferred += 1
                                continue
                            for field, value in result.items():
                                if hasattr(row, field):
                                    setattr(row, field, now_db if field == "checked_at" else value)
                            alerts = (await session.execute(
                                select(AlertModel).where(
                                    AlertModel.signal_id == row.id, AlertModel.enabled.is_(True),
                                    AlertModel.alert_type == "signal_tp_sl")
                            )).scalars().all()
                            for alert in alerts:
                                reason = quarantine_reason(alert)
                                if reason:
                                    logger.warning("Signal alert %s quarantined (%s); outcome not recorded",
                                                   alert.id, reason)
                                    continue
                                # Protect private signals even if a legacy subscription bypassed API checks.
                                if ((row.owner_id is not None and row.owner_id != alert.user_id)
                                        or (row.tenant_id is not None and row.tenant_id != alert.tenant_id)):
                                    logger.warning("Signal alert %s has a mismatched owner or tenant", alert.id)
                                    continue

                                message = (f"Signal {row.symbol} [{row.id[:8]}]: "
                                           f"{result['status']} @ {result['actual_outcome_price']}")
                                session.add(AlertHistoryModel(
                                    id=new_id("alh"), alert_id=alert.id, triggered_at=now_db,
                                    trigger_value=result["actual_outcome_price"],
                                    message=message, delivered=False))
                                alert.triggered_count = (alert.triggered_count or 0) + 1
                                alert.last_triggered = now_db
                                signal_notifications += 1

                                try:
                                    subscribed = json.loads(alert.channels) if isinstance(alert.channels, str) else []
                                except (TypeError, ValueError):
                                    subscribed = []
                                if not isinstance(subscribed, list) or not any(
                                    key in subscribed for key in ("telegram", "bale")
                                ):
                                    continue
                                prefs = await notifier.load_delivery_preferences(session, alert.user_id, alert.tenant_id)
                                scoped_prefs = replace(
                                    prefs, telegram_enabled="telegram" in subscribed and prefs.telegram_enabled is True,
                                    bale_enabled="bale" in subscribed and prefs.bale_enabled is True,
                                )
                                if not (scoped_prefs.telegram_enabled or scoped_prefs.bale_enabled):
                                    continue
                                queued_id = await notifier.notify(
                                    session, user_id=alert.user_id, tenant_id=alert.tenant_id,
                                    event_type="signal_outcome", severity=(
                                        "risk_warning" if result["status"] == "hit_stop" else "material_change"
                                    ), title=message, body="", symbol=row.symbol,
                                    dedupe_key=f"signal_outcome:{row.id}:{alert.id}", prefs=scoped_prefs, now=now,
                                )
                                signal_enqueued += int(queued_id is not None)
                        notified += signal_notifications
                        outbox_enqueued += signal_enqueued
                        evaluated.append({"signal_id": row.id, "symbol": row.symbol,
                                          "status": result["status"]})
                    except Exception:  # noqa: BLE001 — one bad signal never aborts the pass
                        errors += 1
                        logger.exception("SignalEvaluationJob: signal %s failed", row.id)
                await session.commit()
            stats = {
                "evaluated": len(evaluated), "deferred": deferred,
                "notified": notified, "outbox_enqueued": outbox_enqueued, "errors": errors,
                "signals": evaluated,
            }
            # There were pending signals to process but not one of them was
            # evaluated: that is a failed pass, not a successful no-op.
            if errors and not evaluated:
                return JobResult.failure(
                    f"all {errors} pending signal evaluation(s) failed; 0 evaluated",
                    job_name=self._name,
                )
            if errors:
                logger.warning(
                    "SignalEvaluationJob partial: %d evaluated, %d failed", len(evaluated), errors
                )
            return JobResult.success_result(job_name=self._name, data=stats)
        except Exception as e:
            logger.exception("SignalEvaluationJob failed")
            return JobResult.failure(str(e), job_name=self._name)

    @staticmethod
    async def _load_bars(session, symbol, start, end) -> list[dict]:
        """Daily high/low/close bars between the signal's generation and due dates.

        ``quotes.date`` is a Gregorian ISO string written by SyncSnapshotsToQuotesJob.
        Exclude the entire generation day: aggregate daily high/low cannot prove
        the tested price was reached after the signal was issued.
        """
        from sqlalchemy import text

        start_day = start.date().isoformat() if hasattr(start, "date") else str(start)[:10]
        end_day = end.date().isoformat() if hasattr(end, "date") else str(end)[:10]
        rows = (await session.execute(text(
            "SELECT price_max, price_min, price_close, execution_status FROM quotes "
            "WHERE symbol = :sym AND date > :start AND date <= :end AND price_close > 0 "
            "ORDER BY date ASC"
        ), {"sym": symbol, "start": start_day, "end": end_day})).fetchall()
        bars: list[dict] = []
        for price_max, price_min, price_close, execution_status in rows:
            close = float(price_close)
            bars.append({
                "high": float(price_max) if price_max else close,
                "low": float(price_min) if price_min else close,
                "close": close,
                "execution_status": execution_status,
            })
        return bars
