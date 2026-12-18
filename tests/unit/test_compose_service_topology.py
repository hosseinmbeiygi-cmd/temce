"""The compose stack must actually serve the API it advertises.

Audit DEP-01. ``docker-compose.yml`` built the ``backend`` service from the
repository-root ``Dockerfile``, whose CMD is ``python -m ingestion.main`` — a
long-running ingestion engine that never binds a port. The service still
published ``8000:8000`` and the frontend pointed ``NEXT_PUBLIC_API_URL`` at
``http://backend:8000``, so every deployment answered 502 with the health probe
of the API image never running.

These are static checks on the compose file and the Dockerfiles: they need no
daemon and no network. Runtime proof (a container answering
``/api/v1/health``) remains a separate, BLOCKED acceptance step.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "docker-compose.yml"
PRODUCTION_COMPOSE = ROOT / "docker-compose.production.yml"
PRIVATE_ENV_TEMPLATE = ROOT / "docs" / "runbooks" / "PRIVATE_SINGLE_USER.env.example"


@pytest.fixture(scope="module")
def services() -> dict:
    data = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return data["services"]


def test_backend_builds_the_api_image(services: dict) -> None:
    build = services["api"]["build"]

    assert build["dockerfile"] == "Dockerfile.api", (
        "api must build Dockerfile.api; the root Dockerfile runs ingestion.main "
        "and never binds port 8000"
    )


def test_backend_publishes_the_api_port(services: dict) -> None:
    assert "8000:8000" in services["api"]["ports"]


def test_api_image_runs_uvicorn_on_the_published_port() -> None:
    dockerfile = (ROOT / "Dockerfile.api").read_text(encoding="utf-8")

    assert "apps.api.app:app" in dockerfile
    assert "uvicorn" in dockerfile
    assert '"8000"' in dockerfile


def test_ingestion_entrypoint_keeps_its_own_service(services: dict) -> None:
    """Moving the API off the root image must not drop the ingestion process."""
    ingestion = services["ingestion"]

    assert ingestion["build"]["dockerfile"] == "Dockerfile"
    assert "INGESTION_DB_DSN" in " ".join(ingestion["environment"])
    assert "INGESTION_REDIS_URL" in " ".join(ingestion["environment"])


def test_local_stack_has_a_dedicated_scheduler(services: dict) -> None:
    """The API is not the scheduler, so the local stack must still run jobs."""
    scheduler = services["scheduler"]

    assert scheduler["build"]["dockerfile"] == "Dockerfile.scheduler"
    assert scheduler["depends_on"]["timescaledb"]["condition"] == "service_healthy"
    assert scheduler["depends_on"]["redis"]["condition"] == "service_started"
    environment = " ".join(scheduler["environment"])
    assert "DATABASE_URL=" in environment
    assert "REDIS_URL=" in environment
    assert "JOB_QUEUE_TOKEN=" in environment


def test_live_provider_settings_reach_the_local_runtime_services(services: dict) -> None:
    """Private mode must not start with a silent provider configuration gap."""
    for name in ("api", "worker", "scheduler"):
        environment = " ".join(services[name]["environment"])
        assert "BRSAPI_ENABLED=" in environment, name
        assert "BRSAPI_API_KEY=" in environment, name
        assert "BRSAPI_GLOBAL_DAILY_LIMIT=" in environment, name
        assert "BRSAPI_GLOBAL_5MIN_LIMIT=" in environment, name
        assert "BRSAPI_VERIFY_SSL=" in environment, name

    api_environment = " ".join(services["api"]["environment"])
    assert "AUTH_DISABLED=" in api_environment
    assert "REGISTRATION_OPEN=" in api_environment


def test_runtime_services_receive_explicit_auth_signing_configuration(services: dict) -> None:
    """Container images do not contain ``.env``; auth secrets must be injected."""
    for name in ("api", "worker", "scheduler"):
        environment = " ".join(services[name]["environment"])
        assert "SECRET_KEY=${SECRET_KEY:?SECRET_KEY must be set in .env}" in environment, name

    api_environment = " ".join(services["api"]["environment"])
    assert "AUTH_COOKIE_SECURE=${AUTH_COOKIE_SECURE:-false}" in api_environment
    assert "CSRF_ENFORCE_TOKEN=${CSRF_ENFORCE_TOKEN:-true}" in api_environment
    assert "CORS_ORIGINS=${CORS_ORIGINS:-[\"http://localhost:3000\"]}" in api_environment


def test_frontend_does_not_bake_an_internal_docker_api_url_into_browser_config(
    services: dict,
) -> None:
    environment = " ".join(services["frontend"].get("environment", []))

    assert "NEXT_PUBLIC_API_URL=http://api:8000" not in environment
    assert "CURRENCY_API_URL=http://currency:8002" in environment


def test_private_single_user_env_template_is_closed_and_credential_free() -> None:
    """The copyable private template must not enable an unsafe bootstrap state."""
    text = PRIVATE_ENV_TEMPLATE.read_text(encoding="utf-8")

    assert "PRIVATE_MODE=true" in text
    assert "AUTH_DISABLED=false" in text
    assert "REGISTRATION_OPEN=false" in text
    assert "BRSAPI_ENABLED=false" in text
    assert "SECRET_KEY=<" in text
    assert "DEV_POSTGRES_PASSWORD=<" in text
    assert "BRSAPI_API_KEY=<" in text


def test_local_compose_defaults_to_authenticated_private_mode(services: dict) -> None:
    """A forgotten local .env must not silently disable the private gate."""
    for name in ("api", "worker", "scheduler"):
        environment = " ".join(services[name]["environment"])
        assert "PRIVATE_MODE=${PRIVATE_MODE:-true}" in environment, name
        assert "AUTH_DISABLED=${AUTH_DISABLED:-false}" in environment, name
        assert "REGISTRATION_OPEN=${REGISTRATION_OPEN:-false}" in environment, name


def test_production_compose_explicitly_disables_private_bypass() -> None:
    text = PRODUCTION_COMPOSE.read_text(encoding="utf-8")

    assert 'PRIVATE_MODE: "false"' in text
    assert 'AUTH_DISABLED: "false"' in text


def test_dead_ingestion_env_is_not_left_on_the_api_service(services: dict) -> None:
    """The API never imports ``ingestion``; those vars only belong to the engine."""
    environment = " ".join(services["api"]["environment"])

    assert "INGESTION_DB_DSN" not in environment
    assert "INGESTION_REDIS_URL" not in environment


def test_build_dockerfiles_exist_for_the_api_and_ingestion(services: dict) -> None:
    for name in ("api", "ingestion"):
        build = services[name]["build"]
        context = ROOT / build.get("context", ".")
        assert (context / build["dockerfile"]).is_file(), f"{name}: missing {build['dockerfile']}"


def test_every_base_service_builds_from_a_file_that_exists(services: dict) -> None:
    """Audit DEP-02: ``frontend`` pointed at ``./frontend/Dockerfile`` (absent)."""
    missing: list[str] = []
    for name, service in services.items():
        build = service.get("build")
        if not build:
            continue
        context = ROOT / str(build.get("context", "."))
        dockerfile = build.get("dockerfile", "Dockerfile")
        if not (context / dockerfile).is_file():
            missing.append(f"{name}: {context / dockerfile}")

    assert not missing, "compose build targets missing:\n  " + "\n  ".join(missing)


@pytest.fixture(scope="module")
def override_services() -> dict:
    path = ROOT / "docker-compose.override.yml"
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def test_override_only_targets_services_defined_in_base(
    services: dict, override_services: dict
) -> None:
    """An override entry for an unknown service makes the whole project invalid."""
    unknown = set(override_services) - set(services)

    assert not unknown, (
        f"docker-compose.override.yml declares services absent from docker-compose.yml: "
        f"{sorted(unknown)} — compose cannot materialise a service without image/build"
    )


def test_override_build_contexts_exist(override_services: dict) -> None:
    for name, service in override_services.items():
        build = service.get("build")
        if not build:
            continue
        context = ROOT / str(build.get("context", "."))
        dockerfile = build.get("dockerfile", "Dockerfile")
        assert (context / dockerfile).is_file(), f"{name}: missing {context / dockerfile}"
