"""Validate the safe, private-first TEMCE runtime contract.

This command deliberately performs no network or database operation. It is a
configuration gate for a private deployment, not a replacement for the API
readiness endpoint or an isolated migration/restore drill.

Usage::

    python scripts/private_single_user_preflight.py
    python scripts/private_single_user_preflight.py --require-live-provider
    python scripts/private_single_user_preflight.py --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

if __package__ in {None, ""}:
    _PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
    if _PROJECT_ROOT not in sys.path:
        sys.path.insert(0, _PROJECT_ROOT)

_PLACEHOLDER_KEYS = {"", "your-brsapi-api-key", "<کلید واقعی حساب brsapi>"}
_PLACEHOLDER_SECRET_PREFIXES = ("change-me", "your-", "replace_with")


def _is_placeholder_secret(value: str) -> bool:
    normalized = value.strip().lower()
    return (
        not normalized
        or normalized.startswith(_PLACEHOLDER_SECRET_PREFIXES)
        or (normalized.startswith("<") and normalized.endswith(">"))
    )


@dataclass(frozen=True)
class PreflightConfig:
    environment: str
    private_mode: bool
    auth_disabled: bool
    registration_open: bool
    database_url: str
    redis_url: str
    brsapi_enabled: bool
    brsapi_api_key: str
    brsapi_base_url: str
    brsapi_verify_ssl: bool
    brsapi_daily_limit: int
    brsapi_five_min_limit: int
    # A generic local database name is rejected by default.  An operator may
    # explicitly acknowledge ownership/isolation without renaming an existing
    # private database by setting both values to the exact database name.
    private_database_name: str = ""
    private_database_confirmed: bool = False
    # Runtime images do not carry .env; these values must be explicit and
    # non-placeholder before a private stack can safely serve authenticated
    # sessions and worker messages.
    secret_key: str = ""
    gold_api_token_salt: str = ""
    job_queue_enabled: bool = False
    job_queue_token: str = ""


@dataclass(frozen=True)
class PreflightResult:
    ok: bool
    errors: list[str]
    warnings: list[str]
    checks: dict[str, str]


def evaluate(config: PreflightConfig, *, require_live_provider: bool = False) -> PreflightResult:
    """Evaluate configuration without reading or contacting external systems."""

    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, str] = {}

    if config.environment not in {"development", "test"}:
        errors.append("ENV must be development or test for private single-user mode")
        checks["environment"] = "fail"
    else:
        checks["environment"] = "pass"

    if not config.private_mode:
        errors.append("PRIVATE_MODE must be true")
        checks["private_mode"] = "fail"
    else:
        checks["private_mode"] = "pass"

    if config.auth_disabled:
        errors.append("AUTH_DISABLED must be false; private mode does not bypass authentication")
        checks["authentication"] = "fail"
    else:
        checks["authentication"] = "pass"

    if config.registration_open:
        errors.append("REGISTRATION_OPEN must be false after the first admin is created")
        checks["registration"] = "fail"
    else:
        checks["registration"] = "pass"

    if config.database_url.lower().startswith("sqlite"):
        errors.append("DATABASE_URL must target PostgreSQL/TimescaleDB for runtime use")
        checks["database_dialect"] = "fail"
    elif config.database_url.strip():
        database_name = urlsplit(config.database_url).path.rsplit("/", 1)[-1].split("?", 1)[0].lower()
        if database_name in {"my_first_db", "postgres"}:
            explicit_name = config.private_database_name.strip().lower()
            if not (
                config.private_database_confirmed
                and explicit_name
                and explicit_name == database_name
            ):
                errors.append(
                    "DATABASE_URL must target an explicit private application database "
                    "or be explicitly confirmed with TEMCE_PRIVATE_DATABASE_NAME and "
                    "TEMCE_PRIVATE_DATABASE_CONFIRMED=true"
                )
                checks["database_dialect"] = "fail"
            else:
                checks["database_dialect"] = "pass"
        else:
            checks["database_dialect"] = "pass"
    else:
        errors.append("DATABASE_URL is empty")
        checks["database_dialect"] = "fail"

    if config.redis_url.strip():
        checks["redis_config"] = "pass"
    else:
        errors.append("REDIS_URL is empty")
        checks["redis_config"] = "fail"

    if _is_placeholder_secret(config.secret_key):
        errors.append("SECRET_KEY is missing or still a placeholder")
        checks["signing_key"] = "fail"
    else:
        checks["signing_key"] = "pass"

    if _is_placeholder_secret(config.gold_api_token_salt):
        errors.append("GOLD_API_TOKEN_SALT is missing or still a placeholder")
        checks["gold_token_salt"] = "fail"
    else:
        checks["gold_token_salt"] = "pass"

    if config.job_queue_enabled and _is_placeholder_secret(config.job_queue_token):
        errors.append("JOB_QUEUE_TOKEN is required when the worker queue is enabled")
        checks["job_queue_secret"] = "fail"
    else:
        checks["job_queue_secret"] = "pass"

    if not config.brsapi_enabled:
        checks["brsapi"] = "db-only"
        message = "BrsApi is disabled: runtime will use DB-only mode"
        if require_live_provider:
            errors.append(message + " but live provider was required")
        else:
            warnings.append(message)
    else:
        provider_ok = True
        if config.brsapi_api_key.strip().lower() in _PLACEHOLDER_KEYS:
            errors.append("BRSAPI_API_KEY is missing or still a placeholder")
            provider_ok = False
        if not config.brsapi_base_url.lower().startswith("https://"):
            errors.append("BRSAPI_BASE_URL must use HTTPS")
            provider_ok = False
        if not config.brsapi_verify_ssl:
            errors.append("BRSAPI_VERIFY_SSL must be true")
            provider_ok = False
        if config.brsapi_daily_limit <= 0 or config.brsapi_five_min_limit <= 0:
            errors.append("BrsApi request limits must be positive")
            provider_ok = False
        checks["brsapi"] = "pass" if provider_ok else "fail"

    return PreflightResult(
        ok=not errors,
        errors=errors,
        warnings=warnings,
        checks=checks,
    )


def load_config() -> PreflightConfig:
    """Load only environment-backed settings; never expose their values."""

    from brsapi.config import settings as brsapi_settings
    from core.config import settings as core_settings

    dotenv_values: dict[str, str] = {}
    try:
        from dotenv import dotenv_values as read_dotenv_values

        dotenv_values = {
            key: str(value)
            for key, value in read_dotenv_values(Path(__file__).resolve().parents[1] / ".env").items()
            if value is not None
        }
    except Exception:
        # The environment is authoritative; missing optional dotenv support is
        # reported by the checks below rather than exposing a stack trace.
        dotenv_values = {}

    def _env_or_dotenv(name: str) -> str:
        return os.environ.get(name, dotenv_values.get(name, ""))

    return PreflightConfig(
        environment=core_settings.environment,
        private_mode=core_settings.private_mode,
        auth_disabled=core_settings.auth_disabled,
        registration_open=core_settings.registration_open,
        database_url=core_settings.database_url,
        redis_url=core_settings.redis_url,
        brsapi_enabled=brsapi_settings.enabled,
        brsapi_api_key=brsapi_settings.api_key,
        brsapi_base_url=brsapi_settings.base_url,
        brsapi_verify_ssl=brsapi_settings.verify_ssl,
        brsapi_daily_limit=brsapi_settings.global_daily_limit,
        brsapi_five_min_limit=brsapi_settings.global_5min_limit,
        private_database_name=_env_or_dotenv("TEMCE_PRIVATE_DATABASE_NAME"),
        private_database_confirmed=_env_or_dotenv("TEMCE_PRIVATE_DATABASE_CONFIRMED").strip().lower()
        in {"1", "true", "yes", "on"},
        secret_key=core_settings.secret_key,
        gold_api_token_salt=_env_or_dotenv("GOLD_API_TOKEN_SALT"),
        job_queue_enabled=core_settings.job_queue_enabled,
        job_queue_token=_env_or_dotenv("JOB_QUEUE_TOKEN") or _env_or_dotenv("DEV_JOB_QUEUE_TOKEN"),
    )


def _render(result: PreflightResult, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(asdict(result), ensure_ascii=False, indent=2)

    lines = [f"private_single_user_preflight: {'PASS' if result.ok else 'FAIL'}"]
    lines.extend(f"check {name}: {status}" for name, status in result.checks.items())
    lines.extend(f"warning: {warning}" for warning in result.warnings)
    lines.extend(f"error: {error}" for error in result.errors)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--require-live-provider", action="store_true")
    args = parser.parse_args(argv)

    result = evaluate(load_config(), require_live_provider=args.require_live_provider)
    print(_render(result, as_json=args.as_json))
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())

