"""Keep the private single-user readiness gate discoverable and non-mutating."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_private_preflight_target_runs_the_read_only_gate() -> None:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "private-preflight" in text.splitlines()[0]
    start = text.index("private-preflight:")
    end = text.index("\n\n", start)
    target = text[start:end]

    assert "python scripts/private_single_user_preflight.py" in target
    assert "docker" not in target
    assert "migrate" not in target


def test_help_documents_private_preflight_target() -> None:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "private-preflight" in text
    assert "read-only" in text.lower()
