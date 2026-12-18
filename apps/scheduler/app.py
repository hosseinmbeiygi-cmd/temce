from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from core.config import settings
from core.logging import get_logger
from jobs import definitions as job_definitions
from jobs.job_dispatcher import job_dispatcher
from jobs.registry import job_registry

logger = get_logger(__name__)


class SchedulerApp:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(timezone=settings.scheduler_timezone)
        self._queue_enabled = settings.job_queue_enabled
        self._publisher: Any = None
        self._heartbeat_task: asyncio.Task[None] | None = None

    async def _schema_is_current(self) -> bool:
        """Return whether the scheduler database is at the repository head.

        The dedicated scheduler has no HTTP readiness probe in front of it.
        It therefore must perform the same fail-closed schema check before it
        registers jobs; otherwise a stale database can receive writes from
        models that reference columns introduced by unapplied migrations.
        """

        try:
            from alembic.config import Config
            from alembic.script import ScriptDirectory
            from sqlalchemy import text

            from core.database import session_scope

            project_root = Path(__file__).resolve().parents[2]
            config = Config(str(project_root / "alembic.ini"))
            config.set_main_option("script_location", str(project_root / "migrations"))
            heads = tuple(ScriptDirectory.from_config(config).get_heads())
            async with session_scope(readonly=True) as session:
                result = await session.execute(text("SELECT version_num FROM alembic_version"))
                revision = result.scalar_one_or_none()
            return len(heads) == 1 and isinstance(revision, str) and revision == heads[0]
        except Exception as exc:  # noqa: BLE001 — stale/unavailable schema blocks jobs
            logger.warning("Scheduler schema check failed: %s", type(exc).__name__)
            return False

    # ── Execution strategy ────────────────────────────────────────────
    # Queue mode (multi-replica): push the job to Redis — a worker executes it
    # exactly once (distributed lock).  Fallback (single process / no Redis):
    # dispatch in-process exactly like before — see docs/job-queue.md.

    def _get_publisher(self):
        if self._publisher is None:
            from jobs.queue_publisher import get_job_queue_publisher

            self._publisher = get_job_queue_publisher()
        return self._publisher

    async def _execute(self, job_name: str) -> None:
        if self._queue_enabled:
            published = await self._get_publisher().publish(job_name)
            if published is not None:
                logger.info("Scheduler queued job: %s", job_name)
                return
            # Signal generation persists externally visible decisions. When
            # Redis is unavailable, allowing every scheduler replica to fall
            # back to in-process execution can generate duplicate snapshots
            # because the distributed lock backend is unavailable too. Other
            # jobs retain the historical fallback; signals fail closed.
            if job_name == "SignalGenerationJob":
                logger.error(
                    "Signal generation not run: queue unavailable; refusing "
                    "multi-replica in-process fallback"
                )
                return
            # JOB-11: Redis publish failed — fail-open by design.  In-process
            # dispatch means this scheduler replica runs the job directly instead
            # of a worker replica, skipping the dedup/retry/dead-letter guarantees
            # the queue provides.  Under sustained Redis failures, all triggered
            # jobs run in-process and may overlap if max_instances=1 is not
            # enforced by APScheduler.  Set JOB_QUEUE_ENABLED=false explicitly
            # to run always in-process, or investigate Redis connectivity.
            logger.warning(
                "Scheduler could not enqueue %s (Redis down?) — falling back to in-process dispatch;"
                " queue guarantees (dedup, retry, dead-letter) are bypassed for this run",
                job_name,
            )
        logger.info("Scheduler running job in-process: %s", job_name)
        await job_dispatcher.dispatch(job_name)

    def add_job(self, job_name: str, trigger: str = "interval", **kwargs: Any) -> None:
        async def wrapper() -> None:
            await self._execute(job_name)

        # Stable id/name: APScheduler defaults to a random uuid + the wrapper's
        # qualname, which made the job impossible to identify in the admin UI or
        # toggle/remove by name.
        self.scheduler.add_job(wrapper, trigger, id=job_name, name=job_name, **kwargs)
        logger.info(
            "Scheduled job %s with %s (mode=%s)",
            job_name, trigger,
            "queue" if self._queue_enabled else "in-process",
        )

    async def _publish_scheduler_heartbeat(self) -> None:
        """Publish the live job catalogue to Redis for the Data Admin UI.

        The API used to list only the in-process BrsApi registry, so every
        APScheduler job (SyncCodalJob, IndicatorPrecomputeJob, …) was invisible
        and the Jobs tab under-reported the scheduler. The scheduler process now
        writes name/trigger/next_run_time every 30s; the API merges it in.
        """
        import json

        while True:
            try:
                from core.cache import get_cache

                client = get_cache().client
                if client is not None:
                    payload = [
                        {
                            "name": job.id,
                            "next_run_time": job.next_run_time.isoformat()
                            if getattr(job, "next_run_time", None)
                            else None,
                            "trigger": str(job.trigger),
                        }
                        for job in self.scheduler.get_jobs()
                    ]
                    await client.set(
                        "scheduler:jobs",
                        json.dumps(payload, ensure_ascii=False),
                        ex=180,
                    )
            except Exception:  # noqa: BLE001 — heartbeat must never kill the scheduler
                logger.debug("Scheduler heartbeat publish failed", exc_info=True)
            await asyncio.sleep(30)

    def start(self) -> None:
        # ── Register all job classes so dispatcher can find them ──
        job_registry.register_module(job_definitions)

        # ── BrsApi periodic sync jobs (registered via dedicated registry) ──
        from brsapi.jobs.registry import register_all_brsapi_jobs

        brsapi_registry = register_all_brsapi_jobs()
        if self._queue_enabled:
            # Queue mode: APScheduler only *triggers*; workers execute.
            brsapi_registry.run_handler = lambda name: self._get_publisher().publish(name)
        brsapi_registry.register_with_apscheduler(self.scheduler)

        # ── Legacy sync jobs (now proper BaseJob classes with DB sessions) ──
        # JOB-10: max_instances=1 prevents overlap when a tick overruns its interval.
        # APScheduler default is 1, but explicit is clearer and defensively correct.
        # BrsApi's dedicated registry is the sole provider-fetch scheduler.
        # SyncInstrumentsJob and SyncQuotesJob used to fetch the same
        # AllSymbols/type-1 and Index/type-1 payloads again, consuming the
        # shared daily budget and racing the canonical snapshot writer.
        # SyncSnapshotsToQuotesJob below remains as the local read-model
        # bridge and performs no provider request.
        self.add_job("SyncSnapshotsToQuotesJob", trigger="interval", minutes=2, max_instances=1, replace_existing=True)
        # Codal publishes throughout the day; the v2 page is 20 rows, so a
        # 30-minute incremental poll keeps the feed/UI current at trivial cost.
        self.add_job("SyncCodalJob", trigger="interval", minutes=30, max_instances=1, replace_existing=True)
        self.add_job(
            "CodalAttachmentDownloadJob",
            trigger="interval",
            minutes=15,
            max_instances=1,
            replace_existing=True,
        )
        from brsapi.jobs.registry import configured_interval_seconds

        # One complete fund NAV sweep after the latest possible fund session.
        # The job is idempotent per (symbol, date), and skips unverified
        # weekends/holidays. Alerted funds have their own 2-minute job below.
        # An explicit interval override is useful for private deployments,
        # while the safe end-of-day cron remains the default.
        nav_all_interval = configured_interval_seconds("SyncNavAllJob")
        if nav_all_interval is None:
            self.add_job(
                "SyncNavAllJob",
                trigger="cron",
                hour=18,
                minute=5,
                max_instances=1,
                replace_existing=True,
            )
        else:
            self.add_job(
                "SyncNavAllJob",
                trigger="interval",
                seconds=nav_all_interval,
                max_instances=1,
                replace_existing=True,
            )

        nav_alert_interval = configured_interval_seconds("SyncNavAlertedFundsJob") or 120
        self.add_job(
            "SyncNavAlertedFundsJob",
            trigger="interval",
            seconds=nav_alert_interval,
            max_instances=1,
            replace_existing=True,
        )
        alerted_symbols_interval = configured_interval_seconds("SyncAlertedSymbolsJob") or 120
        self.add_job(
            "SyncAlertedSymbolsJob",
            trigger="interval",
            seconds=alerted_symbols_interval,
            max_instances=1,
            replace_existing=True,
        )
        # Audit SCH-06: without max_instances a slow feed lets the next 10-minute
        # tick overlap the still-running ingest (APScheduler default is 1, but explicit is clearer).
        self.add_job(
            "NewsIngestionJob",
            trigger="interval",
            minutes=10,
            max_instances=1,
            replace_existing=True,
        )

        # ── News sentiment NLP: امتیازدهی اخبار عمومی + اختصاصی نماد ──
        # بلافاصله بعد از هر ingestion اخبار اجرا می‌شود (idempotent — فقط ردیف‌های بدون امتیاز).
        self.add_job(
            "NewsSentimentJob",
            trigger="interval",
            minutes=10,
            max_instances=1,
            replace_existing=True,
        )

        # ── News source health: هشدار منبع مرده (بعد از هر ingestion) ──
        # فقط وقتی منابع stale/never-fetched/unregistered وجود دارد تلگرام می‌فرستد؛
        # cooldown از طریق کلید Redis جلوی اسپم را می‌گیرد. خاموشی کامل:
        # NEWS_SOURCE_STALE_MINUTES=0.
        self.add_job(
            "NewsSourceHealthJob",
            trigger="interval",
            minutes=10,
            max_instances=1,
            replace_existing=True,
        )

        # ── News read-path canary halter: هر ۵ دقیقه پاریتی را می‌سنجد ──
        # اگر تطابق legacy vs news_items زیر آستانه برود، حالت را به off
        # برمی‌گرداند (کلید Redis مشترک). خاموشی: NEWS_READ_HALT_ENABLED=false.
        self.add_job(
            "NewsReadPathHalterJob",
            trigger="interval",
            minutes=5,
            max_instances=1,
            replace_existing=True,
        )

        # ── Enterprise Overnight Engine: precompute اندیکاتورها ──
        # ساعات غیربازاری (۱۸:۳۰ و ۲۱:۳۰) — بازار در ۸:۴۵ باز می‌شود؛
        # batch 400 نماد در هر run تا کل بازار در دو شبانه‌روز پوشش داده شود.
        self.add_job(
            "IndicatorPrecomputeJob",
            trigger="cron",
            hour="18,21",
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── Enterprise Overnight Engine: fill فروش ماهانه کدال ──
        # اطلاعیه‌های ماهانه معمولاً اواخر ماه شمسی منتشر می‌شوند؛
        # روزانه یک ساعت بعد از sync کدال چک می‌شود (idempotent).
        self.add_job(
            "MonthlySalesFillJob",
            trigger="cron",
            hour=3,
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── Evaluate user price/volume/RSI alerts against live data ──
        # Runs every 2 minutes so alerts fire shortly after the condition holds.
        self.add_job("EvaluateAlertsJob", trigger="interval", minutes=2, max_instances=1, replace_existing=True)
        # Live multi-timeframe signal generation.  The job itself applies the
        # fail-closed Tehran decision gate, so the 2-minute trigger is cheap
        # outside 09:00–12:30 and never releases a pre-open signal.
        self.add_job(
            "SignalGenerationJob",
            trigger="interval",
            minutes=2,
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        # ── Alert engine: analyse every instrument active in Alerts + deliver notifications ──
        # State lives in the DB (alert_monitors), so a restart resumes without duplicates.
        # The job only reads stored market data; it never calls BrsApi, so it costs no API budget.
        self.add_job("MonitorAlertInstrumentsJob", trigger="interval", minutes=2, max_instances=1, coalesce=True, replace_existing=True)

        # ── Signal TP/SL nightly evaluation (audit F17): evaluate pending due signals
        # against daily bars and record outcomes for signal-linked alerts. 20:00 Tehran
        # — after the session close, before PaperTradingJob (21:00). Idempotent: only
        # signals still in status "pending" are picked up.
        self.add_job("SignalEvaluationJob", trigger="cron", hour=20, minute=0, max_instances=1, replace_existing=True)

        # ── Product signal outcomes: canonical option history only ───────────
        # Runs after options normalization and before paper trading. Missing
        # history remains unavailable; no synthetic price is ever used.
        self.add_job(
            "ProductSignalOutcomeJob",
            trigger="cron",
            hour=20,
            minute=15,
            max_instances=1,
            replace_existing=True,
        )

        # ── Backfill historical data (daily, off-peak hours) ──
        self.add_job(
            "BackfillHistoricalDataJob",
            trigger="cron",
            hour=2,          # Run at 2 AM Tehran time
            minute=0,
            max_instances=1,  # Never run two backfills concurrently
            replace_existing=True,
        )

        # ── Sync fund snapshots into the `funds` table (from synced data) ──
        self.add_job(
            "FundsSyncJob",
            trigger="cron",
            hour=17,
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── Fund auto-discovery: کل Universe صندوق‌ها (Zero-Config) ──
        # هر روز صبح پیش از بازار + هر ۶ ساعت؛ صندوق جدید بدون تغییر کد
        # وارد سیستم می‌شود و Backfill خودکار در JIT انجام می‌گیرد.
        self.add_job(
            "FundDiscoveryJob",
            trigger="cron",
            hour="8,14,20",
            minute=15,
            max_instances=1,
            replace_existing=True,
        )

        # ── NAV مستقل + تطبیق مرجع (Shadow Run) ──
        # پس از به‌روزرسانی NAV روزانه؛ فقط محاسبه/تطبیق، بدون هیچ سفارشی.
        self.add_job(
            "FundNavReconciliationJob",
            trigger="cron",
            hour=18,
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── انتشار Outbox دفتر (at-least-once) ──
        self.add_job(
            "FundNavOutboxRelayJob",
            trigger="interval",
            minutes=5,
            max_instances=1,
            replace_existing=True,
        )

        # ── Paper trading: journal generated signals + settle simulated P&L ──
        self.add_job(
            "PaperTradingJob",
            trigger="cron",
            hour=21,        # After market close, off-peak
            minute=0,
            max_instances=1,
            replace_existing=True,
        )

        # ── Feature store: rebuild ml_engineered_features nightly ─────────
        # Runs at 23:30 — after the 21:00 symbol-detail refresh so the latest
        # details are available to the FeatureEngine. max_instances=1 avoids
        # concurrent runs across scheduler restarts.
        self.add_job(
            "FeatureStoreBuildJob",
            trigger="cron",
            hour=23,
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── Screener daily scores snapshot (nightly) ─────────────────────
        # Runs 15min after the feature store so both nightly jobs don't
        # hammer the DB at the same instant.
        self.add_job(
            "ScreenerDailyScoresJob",
            trigger="cron",
            hour=23,
            minute=45,
            max_instances=1,
            replace_existing=True,
        )

        # ── Screener 110-column model: buy signal generation (every 2 min) ──
        # The job class exists and is exported but was never registered here,
        # so the buy-signal model never ran automatically (audit SCH-110).
        self.add_job(
            "Screener110RunCycleJob",
            trigger="interval",
            minutes=2,
            max_instances=1,
            replace_existing=True,
        )

        # ── DB table retention: trim job_runs / audit_logs / provider_health ──
        # Tables that only ever receive INSERTs grow unbounded without this job
        # (audit finding: unbounded growth). Runs nightly at 3:15 AM, after the
        # backfill job (2:00 AM), well away from the morning market open.
        self.add_job(
            "DatabaseRetentionJob",
            trigger="cron",
            hour=3,
            minute=15,
            max_instances=1,
            replace_existing=True,
        )

        # ── ML artifact lifecycle: prune stale model files ────────────────
        # Keeps 3 latest per algorithm, removes artifacts older than 90 days.
        # Weekly Sunday at 4 AM — low-traffic, well away from nightly rebuilds.
        self.add_job(
            "MlArtifactLifecycleJob",
            trigger="cron",
            day_of_week="sun",
            hour=4,
            minute=0,
            max_instances=1,
            replace_existing=True,
        )

        # ── BrsApi key-readiness probe (hourly) ─────────────────────────
        # 1 request/hour (24/day — negligible vs the 1,500/day cap). While
        # the key is blocked (BRSAPI_ENABLED=false, DB-only mode) this
        # watches for the server-side usage counter reset (HTTP 200 instead
        # of the 302 heavy-file redirect) and notifies so the operator can
        # flip the kill switch back on and run the backlog sync.
        self.add_job(
            "BrsApiReadyCheckJob",
            trigger="interval",
            hours=1,
            max_instances=1,
            replace_existing=True,
        )

        # ── Gold macro: FRED real yield (DFII10) + broad USD (DTWEXBGS) ──
        # FRED publishes once daily (~16:15 ET); a few Tehran-time probes
        # catch the new print. The job self-skips when FRED_API_KEY is unset,
        # so a keyless deployment never fails the scheduler.
        self.add_job(
            "GoldMacroSyncJob",
            trigger="cron",
            hour="6,12,18,22",
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── Gold macro: CFTC Commitment of Traders (gold futures) ──────────
        # CFTC releases the COT report Friday 15:30 ET. The same probe
        # cadence picks it up within hours; the sync upserts by report date
        # so repeated runs never duplicate rows.
        self.add_job(
            "GoldCftcCotSyncJob",
            trigger="cron",
            hour="6,12,18,22",
            minute=45,
            max_instances=1,
            replace_existing=True,
        )

        # ── Gold macro: economic calendar (CPI / NFP / FOMC) ─────────────
        self.add_job(
            "GoldEconomicCalendarSyncJob",
            trigger="cron",
            hour="5,17",
            minute=0,
            max_instances=1,
            replace_existing=True,
        )

        # ── Gold macro: tokenized gold (PAXG / XAUT) premium vs spot ───
        # Reads the BrsApi crypto feed already synced into the DB plus the
        # stored gold spot — no extra market-data subscription.
        self.add_job(
            "GoldTokenizedGoldSyncJob",
            trigger="cron",
            hour="6,12,18,22",
            minute=50,
            max_instances=1,
            replace_existing=True,
        )

        # ── Gold options: daily per-contract IV snapshot (STEP 5-FIX-2) ──
        # One observation per (symbol, as_of, strike) per day feeds
        # iv_rank/iv_percentile; the unique key makes reruns idempotent.
        self.add_job(
            "GoldOptionIvSnapshotJob",
            trigger="cron",
            hour=18,
            minute=20,
            max_instances=1,
            replace_existing=True,
        )

        # ── Monitoring snapshot: data_freshness + market_data_quality_events (F6) ──
        # Runs at 02:30 after the nightly backfill (02:00). Writes freshness
        # watermarks for all major tables, emits staleness events, and evaluates
        # any pending signal_performance rows so signal_weight_accuracy stays
        # up-to-date.
        self.add_job(
            "MonitoringSnapshotJob",
            trigger="cron",
            hour=2,
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # Read-only post-market integrity audit after the daily history sync
        # windows. It writes an operator-visible JSON report and never repairs
        # or forward-fills market data.
        self.add_job(
            "PostMarketIntegrityJob",
            trigger="cron",
            hour=15,
            minute=0,
            max_instances=1,
            replace_existing=True,
        )

        # The backup job is opt-in through TEMCE_BACKUP_ENABLED=true.  Keeping
        # the registration unconditional makes the operational schedule
        # visible, while the job itself remains a no-op unless explicitly
        # enabled by the operator.
        self.add_job(
            "PostMarketBackupJob",
            trigger="cron",
            hour=15,
            minute=30,
            max_instances=1,
            replace_existing=True,
        )

        # ── Dead-letter queue monitor: alert on job:dead build-up ─────────────
        # check_dead_queue() was defined in JobMonitor but never called, so DLQ
        # build-up was silently invisible. This hourly job surfaces it via log
        # WARNING so alerting (Sentry/log aggregation) picks it up.
        self.add_job(
            "DeadQueueMonitorJob",
            trigger="interval",
            hours=1,
            max_instances=1,
            replace_existing=True,
        )

        # ── Normalize raw options into canonical schema (OF6) ─────────────────
        # Runs after BrsApiOptionsJob (18:50) so that today's raw data is
        # already present before the upsert into option_contracts / option_snapshots.
        self.add_job(
            "OptionsNormalizeJob",
            trigger="cron",
            hour=19,
            minute=5,
            max_instances=1,
            replace_existing=True,
        )

        self.scheduler.start()
        logger.info("Scheduler started with %d BrsApi jobs", len(register_all_brsapi_jobs().enabled))
        try:
            self._heartbeat_task = asyncio.get_running_loop().create_task(
                self._publish_scheduler_heartbeat()
            )
        except RuntimeError:
            # start() called outside an event loop (unit tests) — no heartbeat.
            self._heartbeat_task = None

    async def run_forever(self) -> None:
        # JOB-12: Redis init is intentionally non-blocking (create_task, not
        # await).  Jobs triggered before Redis is ready use in-memory locking
        # (single-process fallback), which means two scheduler replicas can
        # dispatch the same job simultaneously during the brief startup window.
        # In production a single scheduler replica is deployed
        # (docker-compose.production.yml), so the overlap risk is low, but
        # callers must not assume distributed locking is guaranteed at startup.
        if not await self._schema_is_current():
            logger.critical("Scheduler startup blocked: database schema migration mismatch")
            raise RuntimeError("schema migration mismatch")

        try:
            from core.cache import get_cache

            asyncio.create_task(get_cache().initialize())
        except Exception:
            logger.warning("Redis cache init failed; scheduler falls back to in-memory locks")
        self.start()
        while True:
            await asyncio.sleep(3600)
