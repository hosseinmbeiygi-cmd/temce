"""Render the deployment workflow's Compose topology without contacting Docker Engine."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
PRODUCTION = "docker-compose.production.yml"


def _release_workflow() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _release_commands() -> str:
    step = next(
        step for step in _release_workflow()["jobs"]["deploy"]["steps"]
        if step.get("name") == "Deploy via Docker Compose"
    )
    return step["run"]


def _release_files() -> list[str]:
    # The regression exercises the exact file stack selected by production
    # deployment, not an independently chosen standalone configuration.
    return list(dict.fromkeys(re.findall(r"-f\s+(docker-compose[.\w-]*\.yml)", _release_commands())))


@pytest.fixture(scope="module")
def release_services() -> dict[str, Any]:
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is unavailable; daemon is not needed")
    files = _release_files()
    assert files, "release workflow does not declare its Compose files"
    result = subprocess.run(
        [
            "docker", "compose", "--env-file", os.devnull,
            *(arg for name in files for arg in ("-f", name)),
            "config", "--no-interpolate", "--no-env-resolution", "--format", "json",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    # Never print raw Compose env config or subprocess stderr.
    assert result.returncode == 0, f"production Compose render exited {result.returncode}"
    return json.loads(result.stdout)["services"]


def test_release_publishes_only_intended_host_bindings(release_services: dict[str, Any]) -> None:
    ports = {
        name: sorted((port.get("host_ip", ""), str(port["published"]), port["target"])
                     for port in service.get("ports", []))
        for name, service in release_services.items() if service.get("ports")
    }
    assert ports == {
        "api": [("127.0.0.1", "8000", 8000)],
        "admin": [("127.0.0.1", "8001", 8001)],
        "nginx": [("", "443", 443), ("", "80", 80)],
    }


def test_release_preserves_one_production_database_and_broker(release_services: dict[str, Any]) -> None:
    assert set(release_services) == {
        "postgres", "redis", "api", "admin", "frontend", "worker", "scheduler",
        "ingestion", "currency", "nginx",
    }
    for name, target, source in (
        ("postgres", "/var/lib/postgresql/data", "postgres_data"),
        ("redis", "/data", "redis_data"),
    ):
        data_mounts = [v["source"] for v in release_services[name]["volumes"] if v["target"] == target]
        assert data_mounts == [source]
        assert not release_services[name].get("ports")


def test_release_connects_all_database_and_http_consumers(release_services: dict[str, Any]) -> None:
    expected = {
        "api": {"postgres", "redis"},
        "admin": {"postgres", "redis"},
        "worker": {"postgres", "redis"},
        "scheduler": {"postgres", "redis"},
        "ingestion": {"postgres", "redis"},
        "currency": {"postgres", "redis"},
        "frontend": {"api", "currency"},
        "nginx": {"api", "frontend", "currency"},
    }
    missing = []
    for consumer, dependencies in expected.items():
        service = release_services[consumer]
        configured = set(service.get("depends_on", {}))
        for dependency in sorted(dependencies):
            if dependency not in configured:
                missing.append(f"{consumer}->{dependency}: missing startup dependency")
            if set(service["networks"]).isdisjoint(release_services[dependency]["networks"]):
                missing.append(f"{consumer}->{dependency}: no common network")
    assert not missing


def test_release_workflow_avoids_dev_merge_build_and_cleanup() -> None:
    workflow = _release_workflow()
    deploy = workflow["jobs"]["deploy"]
    commands = _release_commands()
    assert _release_files() == [PRODUCTION]
    assert "TEMCE_PRODUCTION_TOPOLOGY_VERIFIED" in deploy["if"]
    assert "validate" in deploy["needs"]
    assert "--env-file .env.production" in commands
    assert " up -d --no-build" in commands
    assert "--remove-orphans" not in commands
    assert "prune" not in commands
    assert {service["name"] for service in workflow["jobs"]["build"]["strategy"]["matrix"]["service"]} >= {
        "api", "admin", "worker", "scheduler", "frontend", "ingestion", "currency",
    }


def test_release_proxy_reaches_real_currency_application() -> None:
    nginx = (ROOT / "deploy" / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert re.search(r"upstream\s+currency_upstream\s*\{[^}]*\bserver\s+currency:8002;", nginx, re.S)
    # No URI after the upstream: nginx must preserve the FastAPI path.
    assert re.search(
        r"location\s+\^~\s+/api/v1/currency/\s*\{[^}]*\bproxy_pass\s+http://currency_upstream;",
        nginx,
        re.S,
    )



def test_release_currency_accepts_only_forwarded_platform_identity(
    release_services: dict[str, Any],
) -> None:
    nginx = (ROOT / "deploy" / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    block = re.search(r"location\s+\^~\s+/api/v1/currency/\s*\{([^}]*)}", nginx, re.S)
    assert block
    assert 'proxy_set_header X-User-Id "";' in block.group(1)
    api_env = release_services["api"]["environment"]
    currency_env = release_services["currency"]["environment"]
    assert "SECRET_KEY" in api_env and "SECRET_KEY" in currency_env
    assert api_env["SECRET_KEY"] == currency_env["SECRET_KEY"]
    assert "{SECRET_KEY:?" in currency_env["SECRET_KEY"]
    assert api_env["JWT_ALGORITHM"] == currency_env["JWT_ALGORITHM"]


def test_release_readiness_distinguishes_broker_auth_failure(
    release_services: dict[str, Any],
) -> None:
    assert "PONG" in " ".join(release_services["redis"]["healthcheck"]["test"])
    assert release_services["worker"]["depends_on"]["redis"]["condition"] == "service_healthy"

