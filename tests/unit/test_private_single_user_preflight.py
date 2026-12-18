"""Tests for the non-network private single-user configuration preflight."""

from scripts.private_single_user_preflight import PreflightConfig, evaluate


def _config(**overrides: object) -> PreflightConfig:
    values: dict[str, object] = {
        "environment": "development",
        "private_mode": True,
        "auth_disabled": False,
        "registration_open": False,
        "database_url": "postgresql+asyncpg://market@localhost/market",
        "redis_url": "redis://localhost:6379/0",
        "secret_key": "a-private-signing-key-that-is-not-a-placeholder",
        "gold_api_token_salt": "a-private-golddesk-salt",
        "job_queue_enabled": False,
        "job_queue_token": "",
        "brsapi_enabled": True,
        "brsapi_api_key": "real-key",
        "brsapi_base_url": "https://api.brsapi.ir",
        "brsapi_verify_ssl": True,
        "brsapi_daily_limit": 10000,
        "brsapi_five_min_limit": 1000,
    }
    values.update(overrides)
    return PreflightConfig(**values)


def test_private_single_user_configuration_passes_without_network_calls() -> None:
    result = evaluate(_config())

    assert result.ok is True
    assert result.errors == []
    assert result.warnings == []


def test_authentication_cannot_be_disabled_by_private_mode() -> None:
    result = evaluate(_config(auth_disabled=True))

    assert result.ok is False
    assert any("AUTH_DISABLED" in error for error in result.errors)


def test_private_mode_is_required_for_this_preflight() -> None:
    result = evaluate(_config(private_mode=False))

    assert result.ok is False
    assert any("PRIVATE_MODE" in error for error in result.errors)


def test_private_single_user_requires_registration_to_be_closed() -> None:
    result = evaluate(_config(registration_open=True))

    assert result.ok is False
    assert any("REGISTRATION_OPEN" in error for error in result.errors)


def test_live_provider_requires_key_https_and_tls_verification() -> None:
    result = evaluate(
        _config(
            brsapi_api_key="your-brsapi-api-key",
            brsapi_base_url="http://example.invalid",
            brsapi_verify_ssl=False,
        )
    )

    assert result.ok is False
    assert len(result.errors) == 3
    assert all("real-key" not in message for message in result.errors)


def test_db_only_mode_is_explicit_warning_not_silent_success() -> None:
    result = evaluate(_config(brsapi_enabled=False))

    assert result.ok is True
    assert any("DB-only" in warning for warning in result.warnings)


def test_runtime_secret_placeholders_are_rejected() -> None:
    result = evaluate(
        _config(
            secret_key="<random-stable-signing-key>",
            gold_api_token_salt="<random-golddesk-token-salt>",
            job_queue_enabled=True,
            job_queue_token="<random-job-queue-token>",
        )
    )

    assert result.ok is False
    assert any("SECRET_KEY" in error for error in result.errors)
    assert any("GOLD_API_TOKEN_SALT" in error for error in result.errors)
    assert any("JOB_QUEUE_TOKEN" in error for error in result.errors)


def test_known_shared_database_names_are_rejected() -> None:
    result = evaluate(_config(database_url="postgresql+asyncpg://market@localhost/my_first_db"))

    assert result.ok is False
    assert any("explicit private application database" in error for error in result.errors)


def test_known_shared_database_can_only_pass_with_explicit_operator_confirmation() -> None:
    result = evaluate(
        _config(
            database_url="postgresql+asyncpg://market@localhost/my_first_db",
            private_database_name="my_first_db",
            private_database_confirmed=True,
        )
    )

    assert result.ok is True
    assert result.errors == []


def test_private_database_confirmation_must_match_database_name() -> None:
    result = evaluate(
        _config(
            database_url="postgresql+asyncpg://market@localhost/my_first_db",
            private_database_name="another_private_db",
            private_database_confirmed=True,
        )
    )

    assert result.ok is False
    assert any("explicit private application database" in error for error in result.errors)

