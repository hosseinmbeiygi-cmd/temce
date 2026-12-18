"""Deployment configuration must honor the bounded BrsApi free-tier budget."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_compose_defaults_match_bounded_brsapi_limits() -> None:
    """Every runtime service must use the same safe defaults as the settings model."""
    compose_files = (
        ROOT / "docker-compose.yml",
        ROOT / "docker-compose.override.yml",
        ROOT / "docker-compose.production.yml",
    )

    for path in compose_files:
        text = path.read_text(encoding="utf-8")
        # An override may intentionally inherit the base file.  If a compose
        # file injects the variables itself, its defaults must be bounded.
        if "BRSAPI_GLOBAL_DAILY_LIMIT" in text:
            assert any(
                candidate in text
                for candidate in (
                    "BRSAPI_GLOBAL_DAILY_LIMIT=${BRSAPI_GLOBAL_DAILY_LIMIT:-5000}",
                    "BRSAPI_GLOBAL_DAILY_LIMIT: ${BRSAPI_GLOBAL_DAILY_LIMIT:-5000}",
                )
            ), path
        if "BRSAPI_GLOBAL_5MIN_LIMIT" in text:
            assert any(
                candidate in text
                for candidate in (
                    "BRSAPI_GLOBAL_5MIN_LIMIT=${BRSAPI_GLOBAL_5MIN_LIMIT:-1000}",
                    "BRSAPI_GLOBAL_5MIN_LIMIT: ${BRSAPI_GLOBAL_5MIN_LIMIT:-1000}",
                )
            ), path


def test_compose_has_no_legacy_brsapi_budget_defaults() -> None:
    """The former 10k/day default must not return.

    The current provider plan explicitly permits 1,000 requests per rolling
    five minutes, so that value is not a legacy default.
    """
    for name in ("docker-compose.yml", "docker-compose.override.yml", "docker-compose.production.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "BRSAPI_GLOBAL_DAILY_LIMIT:-10000" not in text, name

