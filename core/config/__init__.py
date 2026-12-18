from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Anchor the env file to the repository, not the process CWD: services started
# from a different directory (tests, scripts, Docker WORKDIR) must still read
# the same repository `.env` without callers pre-processing it.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_FILE = _REPO_ROOT / ".env"


def _strip_inline_comment(value: str) -> str:
    """Strip an unquoted trailing ``# comment`` (quotes protect ``#``)."""
    quote: str | None = None
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[:index]
    return value


def _parse_origin_list(value: Any) -> Any:
    """Parse ``["a", "b"]``, ``'["a"]'`` or ``a, b`` into a list of strings.

    ``python-dotenv`` strips comments for ordinary values, but a value passed
    programmatically (or a quoted scalar) may still carry one; handle both.
    """
    if not isinstance(value, str):
        return value
    raw = _strip_inline_comment(value).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        raw = raw[1:-1].strip()
    if not raw:
        return []
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"CORS_ORIGINS is not a valid JSON list: {raw!r}"
            ) from exc
        if not isinstance(parsed, list):
            raise ValueError(f"CORS_ORIGINS must be a list, got {type(parsed).__name__}")
        return [str(item).strip() for item in parsed if str(item).strip()]
    return [item.strip() for item in raw.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        populate_by_name=True,
        extra="ignore",
    )

    app_name: str = "iran-market-platform"
    debug: bool = False
    environment: str = Field(default="development", alias="ENV")

    server_host: str = "0.0.0.0"
    server_port: int = 8000
    workers: int = 1

    enable_local_tsetmc_backfill: bool = Field(default=False, alias="TEMCE_ENABLE_LOCAL_TSETMC_BACKFILL")
    api_eager_warmup: bool = Field(default=False, alias="API_EAGER_WARMUP")
    database_url: str = Field(default="postgresql+asyncpg://market:market@localhost:5432/market", alias="DATABASE_URL")
    database_replica_url: str | None = Field(default=None, alias="DATABASE_REPLICA_URL")
    database_pool_size: int = 20
    database_max_overflow: int = 30
    # Seconds a request waits for a pooled connection before failing instead
    # of queueing forever under saturation.
    database_pool_timeout: float = Field(default=30.0, ge=1.0)
    # Recycle connections periodically so a pooler/failover that silently
    # drops idle backends cannot hand out dead sockets (pre-ping also covers
    # this, but recycling bounds the age of long-lived connections).
    database_pool_recycle: int = Field(default=1800, ge=60)
    database_echo: bool = False
    # If true, read-only endpoints (screener, analytics, funds overview) use replica
    database_replica_enabled: bool = Field(default=False, alias="DATABASE_REPLICA_ENABLED")

    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    redis_default_ttl: int = 300

    log_level: str = "INFO"
    log_format: str = "json"
    log_file: str | None = None

    api_prefix: str = "/api/v1"
    api_title: str = "Iran Market Platform API"
    api_version: str = "0.1.0"
    api_max_page_size: int = Field(default=1000, ge=1, le=10_000)
    # Funds merged-list cache TTL (seconds). The brsapi_symbol_snapshots
    # latest-per-symbol query is expensive; this keeps the /funds endpoints
    # snappy while staying within a few sync intervals.
    fund_cache_ttl_seconds: float = Field(default=120.0, ge=1.0)
    # Signal generation runs on a two-minute scheduler cadence.  A bounded
    # timeout prevents a slow market-data/ML pass from overlapping the next
    # cycle; timeout is fail-closed and can be tuned per deployment.
    signal_generation_timeout_seconds: float = Field(
        default=105.0,
        ge=5.0,
        le=600.0,
        alias="SIGNAL_GENERATION_TIMEOUT_SECONDS",
    )
    # Smart Screener V2 per-IP rate limit. The endpoint hits expensive
    # scoring pipelines; the cap prevents a single client from monopolising
    # the worker pool.
    screener_v2_rate_window_seconds: int = Field(default=60, ge=1)
    screener_v2_rate_max: int = Field(default=30, ge=1)
    # Safe-by-default: restricted to the documented local dev origin.
    # Set CORS_ORIGINS explicitly for other origins (e.g. ["https://yourdomain.com"]).
    # ``NoDecode`` keeps the raw string so the validator can accept a JSON
    # list, a single quoted origin, or a comma-separated list.
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default=["http://localhost:3000", "http://127.0.0.1:3000"], alias="CORS_ORIGINS"
    )

    # Proxy addresses (IPs or CIDRs) whose X-Forwarded-For is trusted for rate
    # limiting and audit logging (audit SEC-06). Empty = trust nobody and use
    # the socket peer address: a client-supplied header can then never mint a
    # fresh rate-limit bucket. Production behind nginx must list the proxy.
    trusted_proxies: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="TRUSTED_PROXIES"
    )

    # SEC-08: the very first registration may bootstrap the owner account as
    # admin. Registration is serialized (PostgreSQL advisory lock), and this
    # dial lets an operator provision the admin out-of-band instead.
    bootstrap_first_admin: bool = Field(default=True, alias="BOOTSTRAP_FIRST_ADMIN")
    # SEC-08b: controls whether the public /auth/register endpoint accepts new
    # users. Default True for backward-compat in development; production
    # docker-compose sets this to false (admin creates users via management panel).
    google_client_id: str = Field(default="", alias="GOOGLE_CLIENT_ID")
    google_client_secret: SecretStr = Field(default=SecretStr(""), alias="GOOGLE_CLIENT_SECRET")
    google_redirect_uri: str = Field(default="", alias="GOOGLE_REDIRECT_URI")
    registration_open: bool = Field(default=True, alias="REGISTRATION_OPEN")

    secret_key: str = Field(default="change-me-in-production", alias="SECRET_KEY")
    # Explicit, auditable auth bypass (API-008). Never inferred from ENV.
    auth_disabled: bool = Field(default=False, alias="AUTH_DISABLED")
    # Private-first operation keeps authentication and tenant identity intact,
    # while allowing the explicitly selected private operator to exercise all
    # product capabilities without a plan or usage counter. It is disabled by
    # default and must not be enabled for staging/production deployments.
    private_mode: bool = Field(default=False, alias="PRIVATE_MODE")
    # FE-06 migration. None = environment default: the legacy ?token= handshake
    # is rejected in production/staging and accepted only in development.
    # There is no removal date — the production default is already off.
    ws_allow_legacy_token: bool | None = Field(default=None, alias="WS_ALLOW_LEGACY_TOKEN")
    default_currency: str = Field(default="TOMAN", alias="DEFAULT_CURRENCY")
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 30
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    bcrypt_rounds: int = 12
    max_login_attempts: int = 5
    lockout_minutes: int = 15
    session_timeout_minutes: int = 30
    enable_csrf: bool = True

    # MFA enforcement policy. Empty list + False (defaults) = optional MFA.
    # A user whose role is listed (or everyone when MFA_REQUIRED_FOR_ALL is
    # true) must enroll after their next password login: the login response
    # returns ``mfa_enrollment_required`` and no tokens until TOTP is
    # confirmed via POST /auth/mfa/enroll/*.
    mfa_required_roles: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="MFA_REQUIRED_ROLES"
    )
    mfa_required_for_all: bool = Field(default=False, alias="MFA_REQUIRED_FOR_ALL")

    # httpOnly refresh-token cookie (auth): keeps the long-lived token out of
    # localStorage/JS so XSS cannot exfiltrate it.
    auth_cookie_name: str = Field(default="im_refresh", alias="AUTH_COOKIE_NAME")
    auth_cookie_secure: bool = Field(default=False, alias="AUTH_COOKIE_SECURE")
    auth_cookie_domain: str = Field(default="", alias="AUTH_COOKIE_DOMAIN")
    auth_cookie_samesite: str = Field(default="lax", alias="AUTH_COOKIE_SAMESITE")
    # Double-submit CSRF token (readable by JS, echoed back in the header).
    # Issued alongside the refresh cookie; required on unsafe requests that
    # carry a cookie session. See CSRFMiddleware.
    csrf_cookie_name: str = Field(default="im_csrf", alias="CSRF_COOKIE_NAME")
    csrf_header_name: str = Field(default="X-CSRF-Token", alias="CSRF_HEADER_NAME")
    csrf_enforce_token: bool = Field(default=True, alias="CSRF_ENFORCE_TOKEN")
    # Defense-in-depth: strip markup/control characters from JSON request
    # bodies before handlers see them (see InputSanitizationMiddleware).
    enable_input_sanitization: bool = True
    api_key_header: str = "X-API-Key"

    # Only auto-create tables when explicitly enabled (dev mode without running
    # alembic). Production must use Alembic migrations — never create_all.
    database_auto_create_tables: bool = False

    data_dir: str = str(_REPO_ROOT / "data")
    storage_backend: str = "local"
    s3_bucket: str | None = None

    provider_default_timeout: int = 30
    provider_max_retries: int = 3
    provider_rate_limit_per_minute: int = 300  # Personal system: generous default

    # Per-endpoint rate limits: {"path_pattern": "max_requests_per_minute"}
    # These override the default provider_rate_limit_per_minute for specific endpoints.
    # Example: {"/api/v1/signals": 10, "/api/v1/backtests/run": 5, "/api/v1/ml/train": 2}
    endpoint_rate_limits: dict[str, int] = Field(
        default_factory=lambda: {
            # ── Signals & Recommendations ──
            "/api/v1/signals": 10,
            "/api/v1/signal-insights": 10,
            "/api/v1/signal-insights/generate": 5,
            # ── Backtesting (expensive) ──
            "/api/v1/backtests/run": 5,
            "/api/v1/backtests/generate": 5,
            "/api/v1/backtests/cascade": 2,
            "/api/v1/backtests/adaptive": 2,
            # ── ML (expensive) ──
            "/api/v1/ml/train": 2,
            "/api/v1/ml/predict": 20,
            "/api/v1/ml/evaluate": 5,
            # ── Portfolios & Alerts ──
            "/api/v1/portfolios": 30,
            "/api/v1/alerts": 120,
            "/api/v1/alerts/monitors": 120,
            "/api/v1/alerts/engine/health": 120,
            "/api/v1/alerts/engine/portfolio": 120,
            "/api/v1/alerts/engine/settings": 120,
            "/api/v1/alerts/engine/notifications": 120,
            "/api/v1/symbols/search": 120,
            "/api/v1/symbols/sectors": 120,
            "/api/v1/watchlist": 60,
            # ── Screener ──
            "/api/v1/screener-v2": 20,
            "/api/v1/screener-v2/run": 5,
            "/api/v1/screener110": 20,
            # ── Chat & Assistant ──
            "/api/v1/chat": 20,
            "/api/v1/stock-assistant": 15,
            "/api/v1/assistant": 15,
            "/api/v1/compose": 10,
            # ── Data Import (expensive) ──
            "/api/v1/data-import": 5,
            "/api/v1/data-import/sync": 2,
            # ── Auth (strict) ──
            # login 20/min: every browser request shares one proxy IP in this
            # single-user deployment, so 10/min locked the owner out during
            # any testing burst; brute-force stays capped and bcrypt-bound.
            "/api/v1/auth/login": 20,
            "/api/v1/auth/register": 5,
            "/api/v1/auth/change-password": 5,
            "/api/v1/auth/refresh": 30,
            # ── Read-only (generous) ──
            "/api/v1/heatmap": 60,
            "/api/v1/news": 60,
            "/api/v1/codal": 30,
            "/api/v1/economic-calendar": 30,
            "/api/v1/macro": 30,
            "/api/v1/decision-engine": 30,
            "/api/v1/recommendations": 30,
            "/api/v1/funds": 30,
            "/api/v1/bourse": 30,
            "/api/v1/futures": 30,
            "/api/v1/commodity": 30,
            "/api/v1/crypto": 30,
            # ── Forecast (public but DB/Redis-backed — cap anonymous abuse) ──
            "/api/v1/forecast": 30,
            "/api/v1/forecast-engine": 30,
        },
        description="Per-endpoint rate limits (requests per minute)",
    )

    # Rate limit response headers
    rate_limit_include_headers: bool = True  # Add X-RateLimit-* headers to responses

    tsetmc_base_url: str = "https://tsetmc.com"

    tsetmc_api_key: str = ""
    tsetmc_ws_url: str | None = None
    codal_base_url: str = "https://codal.ir"
    codal_api_key: str = ""
    codal_excel_dir: str = Field(default="", alias="CODAL_EXCEL_DIR")
    fipiran_api_key: str = ""
    # FRED (St. Louis Fed) key used by the gold macro sync/backfill. Read from
    # the same repository `.env` as every other setting.
    fred_api_key: str = Field(default="", alias="FRED_API_KEY")

    ml_model_dir: str = str(_REPO_ROOT / "data" / "models")
    ml_default_batch_size: int = 2048
    ml_device: str = "cpu"
    ml_random_seed: int = 42
    ml_experiment_tracker_uri: str | None = None

    backtest_default_capital: float = 1_000_000_000
    backtest_default_commission_pct: float = 0.0035
    backtest_default_slippage_bps: float = 10.0

    monitoring_enabled: bool = True
    metrics_path: str = "/metrics"
    otlp_endpoint: str | None = None
    sentry_dsn: str | None = None
    sentry_traces_sample_rate: float = 0.1

    # Centralized log aggregation (Redis Streams). Enable in multi-service
    # deployments where a collector (Loki/Vector) tails the stream.
    log_aggregation_enabled: bool = False
    log_aggregation_source: str = "api"

    # Ingestion service boundary (Q2 P1)
    ingestion_enabled: bool = Field(default=True, alias="INGESTION_ENABLED")
    ingestion_api_prefix: str = Field(default="/api/v1/ingestion", alias="INGESTION_API_PREFIX")
    ingestion_max_concurrent: int = Field(default=3, alias="INGESTION_MAX_CONCURRENT")

    jobs_max_concurrent: int = 4
    jobs_default_timeout_minutes: int = 30
    scheduler_timezone: str = "Asia/Tehran"
    # Dead-letter alerting (Q2 P1): if job:dead length exceeds this, Telegram fires
    dl_alert_threshold: int = Field(default=50, alias="DL_ALERT_THRESHOLD")
    dl_alert_cooldown_seconds: int = Field(default=3600, alias="DL_ALERT_COOLDOWN_SECONDS")

    # ── Distributed job queue (Redis) ────────────────────────────────────
    # When enabled, the scheduler only *pushes* jobs to a Redis queue and
    # dedicated worker replicas consume + execute them (required for
    # multi-replica Docker Swarm deployments so a job never runs twice).
    # In development (single process) keep this OFF so the scheduler runs
    # jobs in-process — see docs/job-queue.md.
    job_queue_enabled: bool = Field(default=False, alias="JOB_QUEUE_ENABLED")
    job_queue_name: str = Field(default="job:queue", alias="JOB_QUEUE_NAME")
    # Shared secret workers use to authenticate queue messages. When empty a
    # per-process random token is used (dev fallback only — set it in prod).
    job_queue_token: str = Field(default="", alias="JOB_QUEUE_TOKEN")
    # TTL (seconds) for the distributed per-job lock taken by the consumer.
    job_queue_lock_ttl: int = Field(default=300, alias="JOB_QUEUE_LOCK_TTL")
    # Failed jobs are re-pushed to the *main* queue (attempt counter incremented)
    # until max_retries, then moved to the dead-letter list for manual review.
    job_queue_dead_letter: str = Field(default="job:dead", alias="JOB_QUEUE_DEAD_LETTER")
    job_queue_consumer_timeout: int = Field(default=1, alias="JOB_QUEUE_CONSUMER_TIMEOUT")

    # ── News module: read-path feature flag (spec NEWS_MODULE_SPEC_FILLED) ──
    # When True, the /news read endpoints serve from the new ``news_items``
    # schema (migration 0054) instead of the legacy ``news_articles`` table.
    # Writes ALWAYS go to both tables (legacy + dual-write) regardless of
    # this flag, so flipping it back to False is always data-safe.
    news_read_from_items: bool = Field(default=False, alias="NEWS_READ_FROM_ITEMS")

    # ── Canary rollout of NEWS_READ_FROM_ITEMS (docs/RUNBOOK_NEWS_READ_CANARY.md) ──
    # ``news_read_mode`` is the rollout dial: ``off`` (legacy reads only),
    # ``shadow`` (serve legacy, probe news_items, compare + count parity),
    # ``canary`` (serve news_items for a deterministic fraction of
    # requests, shadow for the rest), ``full`` (serve news_items only).
    # The boolean ``news_read_from_items`` stays for backwards compat: it
    # forces ``full`` when set. Auto-halt watches the parity counters.
    news_read_mode: str = Field(default="off", alias="NEWS_READ_MODE")
    news_read_canary_percent: int = Field(default=10, alias="NEWS_READ_CANARY_PERCENT")
    # Parity floor (% of compared requests whose item-ids must match).
    # Below this, the halter flips NEWS_READ_MODE back to ``off``.
    news_read_parity_floor_percent: int = Field(default=99, alias="NEWS_READ_PARITY_FLOOR_PERCENT")
    # Minimum compared requests in a job window before auto-halt may judge.
    news_read_parity_min_samples: int = Field(default=50, alias="NEWS_READ_PARITY_MIN_SAMPLES")
    # 0 disables the auto-halter (manual rollout only).
    news_read_halt_enabled: bool = Field(default=True, alias="NEWS_READ_HALT_ENABLED")

    # HTTP error-rate tripwire for the same halter: parity divergence alone
    # cannot see infrastructure failures — e.g. the 2026-09-20 shadow window
    # had an 8-minute Postgres OOM burst (338 HTTP 500s) that parity
    # accounting never saw because failed requests never produce a page to
    # compare. Counted in the SAME window as the parity counters, so the
    # halter can trip on `5xx_rate >= percent` with at least `min_total`.
    news_read_http_error_halt_enabled: bool = Field(
        default=True, alias="NEWS_READ_HTTP_ERROR_HALT_ENABLED"
    )
    news_read_http_error_max_percent: float = Field(
        default=20.0, alias="NEWS_READ_HTTP_ERROR_MAX_PERCENT"
    )
    news_read_http_error_min_total: int = Field(
        default=100, alias="NEWS_READ_HTTP_ERROR_MIN_TOTAL"
    )

    # ── News source health / dead-source alerting ──────────────────────
    # A source is "stale" when last_fetched_at is older than this window.
    # The ingestion cadence is 10 min, so 120 min = 12 consecutive missed
    # runs (the spec's alert threshold). 0 disables the alert entirely.
    news_source_stale_minutes: int = Field(default=120, alias="NEWS_SOURCE_STALE_MINUTES")
    # Sources without any successful fetch ever (last_fetched_at IS NULL)
    # older than this age count as "never fetched" in the health report.
    news_source_never_fetched_hours: int = Field(default=24, alias="NEWS_SOURCE_NEVER_FETCHED_HOURS")
    # Cooldown (seconds) between Telegram notifications for the same stale
    # sources — mirrors the dead-letter alert pattern (queue_consumer.py).
    news_source_alert_cooldown_seconds: int = Field(default=3600, alias="NEWS_SOURCE_ALERT_COOLDOWN_SECONDS")
    # Lease for a worker's processing list. After expiry, a new consumer can
    # safely recover messages left behind by a crashed worker.
    job_queue_lease_seconds: int = Field(default=600, alias="JOB_QUEUE_LEASE_SECONDS")

    # Telegram notifications (optional)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # Bale messenger notifications (optional) — Bot API at tapi.bale.ai
    bale_bot_token: str = ""

    # ── Corporate-action price adjustment for indicators (audit §2) ─────
    # When true, the indicator layer (nightly stock_indicators_snapshot
    # precompute + the JIT read-through) reads vw_daily_history_adjusted
    # (migration 0108) so capital increases / bonus shares / DPS cannot
    # corrupt multi-year MAs, RSI or MACD. Set false to read raw TSETMC
    # prices again; the reader ALSO falls back to raw automatically when the
    # view is missing, so a half-deployed migration is never a hard failure.
    # Factor semantics: services/corporate_action_service.py.
    indicator_adjusted_prices: bool = Field(
        default=True, alias="INDICATOR_ADJUSTED_PRICES"
    )

    # ── Gold feature block (STEP 7B) ──────────────────────────────────────
    # Forward-looking horizon (days) for ``gold_event_in_next_N_days``: how
    # far ahead a *scheduled* high-volatility calendar event counts.  The
    # schedule is known in advance (with provenance), so a forward window is
    # not a look-ahead — but a row that was revealed or rescheduled after
    # the feature's timestamp is refused.
    gold_event_horizon_days: int = Field(
        default=7, ge=0, le=60, alias="GOLD_EVENT_HORIZON_DAYS"
    )
    # Minimum observations before a rolling z-score is meaningful.  A short
    # window produces a huge, unstable z-score; below this the feature is
    # reported as missing instead of a fabricated number.
    gold_bubble_min_observations: int = Field(
        default=30, ge=2, le=10_000, alias="GOLD_BUBBLE_MIN_OBSERVATIONS"
    )
    # DTWEXBGS is a broad index (levels are not the classic DXY 95/105 scale),
    # so its posture thresholds come from the stored history's percentiles.
    gold_dxy_min_samples: int = Field(
        default=30, ge=2, le=10_000, alias="GOLD_DXY_MIN_SAMPLES"
    )
    gold_dxy_percentile_low: float = Field(
        default=20.0, gt=0, lt=100, alias="GOLD_DXY_PERCENTILE_LOW"
    )
    gold_dxy_percentile_high: float = Field(
        default=80.0, gt=0, le=100, alias="GOLD_DXY_PERCENTILE_HIGH"
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def validate_cors_origins(cls, value: Any) -> Any:
        return _parse_origin_list(value)

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def validate_trusted_proxies(cls, value: Any) -> Any:
        return _parse_origin_list(value)

    @field_validator("mfa_required_roles", mode="before")
    @classmethod
    def validate_mfa_required_roles(cls, value: Any) -> Any:
        return _parse_origin_list(value)

    @model_validator(mode="after")
    def validate_dxy_percentiles(self) -> Settings:
        if self.gold_dxy_percentile_low >= self.gold_dxy_percentile_high:
            raise ValueError(
                "GOLD_DXY_PERCENTILE_LOW must be lower than "
                "GOLD_DXY_PERCENTILE_HIGH"
            )
        return self


    @field_validator("ml_device")
    @classmethod
    def validate_ml_device(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"cpu", "mps"} and not normalized.startswith("cuda"):
            raise ValueError("ML_DEVICE must be cpu, mps, or cuda[:index]")
        return normalized

    @field_validator("auth_cookie_samesite")
    @classmethod
    def validate_auth_cookie_samesite(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"lax", "strict", "none"}:
            raise ValueError("AUTH_COOKIE_SAMESITE must be lax, strict, or none")
        return normalized

    @field_validator("auth_cookie_secure", mode="after")
    @classmethod
    def validate_cookie_secure_for_samesite(cls, value: bool, info) -> bool:  # type: ignore[no-untyped-def]
        # SameSite=None requires Secure per spec; Lax/Strict may be Secure or not
        # depending on deployment, but None without Secure is always rejected by browsers.
        samesite = (info.data.get("auth_cookie_samesite") or "lax").lower() if isinstance(info.data, dict) else "lax"
        if samesite == "none" and not value:
            raise ValueError("AUTH_COOKIE_SAMESITE=none requires AUTH_COOKIE_SECURE=true")
        return value

    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        if value.strip().lower() == "none":
            raise ValueError("JWT_ALGORITHM=none is not allowed")
        return value

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def ws_legacy_token_enabled(self) -> bool:
        if self.ws_allow_legacy_token is not None:
            return self.ws_allow_legacy_token
        return self.environment not in {"production", "staging"}

    @property
    def is_development(self) -> bool:
        return self.environment in ("development", "test")

    def validate_production(self) -> None:
        # Staging is reachable from the network too; it must not run with the
        # insecure development defaults (audit CFG-02 / SEC-05).
        if self.environment not in {"production", "staging"}:
            return
        errors: list[str] = []
        if not self.secret_key.strip() or self.secret_key.startswith("change-me-in-production"):
            errors.append("SECRET_KEY must be changed from default in production")
        if self.auth_disabled:
            errors.append("AUTH_DISABLED must be false in production/staging")
        if self.private_mode:
            errors.append("PRIVATE_MODE must be false in production/staging")
        if self.cors_origins == ["*"]:
            errors.append("CORS_ORIGINS must be restricted in production")
        if self.database_url.startswith("sqlite"):
            errors.append("SQLite cannot be used in production")
        if not self.auth_cookie_secure:
            errors.append("AUTH_COOKIE_SECURE must be true in production (refresh cookie would travel over plain HTTP)")
        if self.ws_allow_legacy_token is True:
            errors.append(
                "WS_ALLOW_LEGACY_TOKEN must not be enabled in production/staging; "
                "clients must use POST /auth/ws-ticket"
            )
        if self.otlp_endpoint is None:
            errors.append("OTLP_ENDPOINT should be configured for observability in production")
        if errors:
            raise RuntimeError("Production config validation failed:\n" + "\n".join(f"  - {e}" for e in errors))

    @property
    def database_replica_url_async(self) -> str | None:
        if not self.database_replica_url:
            return None
        url = self.database_replica_url
        if "postgres" in url and "+" not in url.split("://", 1)[0]:
            return url.replace("://", "+asyncpg://", 1)
        return url

    @property
    def database_url_async(self) -> str:
        if self.database_url.startswith("sqlite"):
            return self.database_url.replace("sqlite://", "sqlite+aiosqlite://", 1)
        if "postgres" in self.database_url:
            # Already has a driver suffix like +asyncpg or +psycopg2
            if "+" in self.database_url.split("://", 1)[0]:
                return self.database_url
            return self.database_url.replace("://", "+asyncpg://", 1)
        return self.database_url

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def ml_model_path(self) -> Path:
        p = Path(self.ml_model_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()


def should_start_embedded_scheduler(
    environment: str,
    disable_value: str | None,
    enable_value: str | None,
) -> bool:
    """Decide whether the API process should own APScheduler jobs.

    Development and test API processes share an event loop with HTTP traffic.
    Running sync jobs there can starve requests while a database is busy, so
    the embedded scheduler is opt-in in those environments. Explicit disable
    wins over enable to keep production deployment flags fail-safe.
    """

    truthy = {"1", "true", "yes", "on"}
    if disable_value is not None:
        return disable_value.strip().lower() not in truthy
    if enable_value is not None:
        return enable_value.strip().lower() in truthy
    return environment.strip().lower() not in {"development", "test"}


@contextmanager
def patch_settings(**overrides: Any) -> Generator[Settings, None, None]:
    """Temporarily override settings fields in tests (CFG-13).

    Usage::

        with patch_settings(environment="test", debug=True) as s:
            assert s.is_production is False

    Restores every field on exit so test isolation is guaranteed even when
    ``settings`` is a module-level singleton accessed directly.
    """
    original: dict[str, Any] = {k: getattr(settings, k) for k in overrides}
    try:
        for k, v in overrides.items():
            object.__setattr__(settings, k, v)
        yield settings
    finally:
        for k, v in original.items():
            object.__setattr__(settings, k, v)

