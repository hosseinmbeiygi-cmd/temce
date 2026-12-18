from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import Field, PostgresDsn, field_validator
from pydantic_settings import BaseSettings

_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class SourceType(StrEnum):
    TSETMC_MARKETWATCH = "tsetmc_marketwatch"
    TSETMC_TRADES = "tsetmc_trades"
    TSETMC_ORDERBOOK = "tsetmc_orderbook"
    TSETMC_OPTIONS = "tsetmc_options"
    TSETMC_FUTURES = "tsetmc_futures"
    IFB = "ifb"
    IME_ENERGY = "ime_energy"
    CODAL = "codal"
    FINPY_TSE = "finpy_tse"
    TSETMC_LIB = "tsetmc_lib"
    TEHRAN_STOCKS = "tehran_stocks"
    TSE_UTILS = "tse_utils"


class StorageType(StrEnum):
    POSTGRES = "postgres"
    TIMESCALEDB = "timescaledb"


class IngestionConfig(BaseSettings):
    # Repository-anchored, not CWD-relative (CFG-06).
    model_config = {"env_prefix": "INGESTION_", "env_file": str(_ENV_FILE), "extra": "ignore"}

    enabled_sources: list[SourceType] = Field(
        default=list(SourceType),
        description="Active data sources",
    )

    max_retries: int = Field(default=3, ge=0)
    retry_backoff_base: float = Field(default=2.0, ge=1.0)
    retry_max_delay: float = Field(default=60.0, ge=1.0)

    request_timeout: float = Field(default=30.0, ge=1.0)
    connection_pool_size: int = Field(default=20, ge=1)

    # ING-02: single config-driven rate limit applied by HttpClient per upstream host.
    # Replaces the hardcoded per-source RateLimiter instances.
    http_rate_limit_calls: int = Field(default=5, ge=1, description="Max requests per http_rate_limit_period per upstream host")
    http_rate_limit_period: float = Field(default=1.0, ge=0.1, description="Window in seconds for http_rate_limit_calls")

    lake_bucket_raw: str = Field(default="raw-payloads")
    lake_bucket_parsed: str = Field(default="parsed-data")
    lake_endpoint: str = Field(default="http://minio:9000")
    lake_access_key: str = Field(default="minioadmin")
    lake_secret_key: str = Field(default="minioadmin")
    lake_region: str = Field(default="us-east-1")

    db_dsn: PostgresDsn = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5433/marketdb",
    )
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)

    redis_url: str = Field(default="redis://localhost:6379/0")

    scheduler_interval_seconds: int = Field(default=15, ge=1, le=3600)
    # Tehran TSE/IFB ingestion window: pre-open starts at 08:45 and the
    # continuous session closes at 12:30.  Signal decisions use their own
    # stricter 09:00 gate in ``jobs.market_hours``.
    market_open: str = Field(default="08:45")
    market_close: str = Field(default="12:30")
    market_timezone: str = Field(default="Asia/Tehran")

    dedup_window_minutes: int = Field(default=60, ge=1)

    @field_validator("db_dsn", mode="before")
    @classmethod
    def coerce_dsn(cls, v: Any) -> str:
        return str(v)

    @property
    def market_hours_enabled(self) -> bool:
        return bool(self.market_open and self.market_close)
