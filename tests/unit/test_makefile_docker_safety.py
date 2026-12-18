"""Keep routine Docker shutdown recoverable for local market data."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_routine_docker_down_does_not_remove_volumes() -> None:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")

    start = text.index("docker-down:")
    end = text.index("\n\n", start)
    routine = text[start:end]

    assert "docker compose down" in routine
    assert "down -v" not in routine


def test_volume_removal_requires_an_explicit_confirmation_token() -> None:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")

    start = text.index("docker-purge-local:")
    end = text.index("docker-logs:", start)
    purge = text[start:end]

    assert "CONFIRM" in purge
    assert "DELETE_LOCAL_VOLUMES" in purge
    assert "docker compose down -v" in purge

