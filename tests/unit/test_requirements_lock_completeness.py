from __future__ import annotations

import re
from pathlib import Path


_REQUIREMENT_NAME = re.compile(r"^([A-Za-z0-9_.-]+)(?:\[[^]]+\])?(?:[<>=!~].*)?$")
_LOCK_NAME = re.compile(r"^([A-Za-z0-9_.-]+)==")


def _normalise(name: str) -> str:
    return name.replace("_", "-").replace(".", "-").lower()


def test_all_runtime_direct_requirements_are_in_lockfile() -> None:
    root = Path(__file__).resolve().parents[2]
    direct = {
        _normalise(match.group(1))
        for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if (match := _REQUIREMENT_NAME.match(line.strip()))
    }
    locked = {
        _normalise(match.group(1))
        for line in (root / "requirements.lock").read_text(encoding="utf-8").splitlines()
        if (match := _LOCK_NAME.match(line.strip()))
    }

    assert direct - locked == set()
