#!/usr/bin/env python3
"""Run Alembic only after an explicit private-database safety gate.

This command is the mutation boundary for the local/private migration target.
It refuses production mode, unconfirmed generic database names, invalid private
runtime configuration, and calls without an explicit operator confirmation.
It performs no backup or data repair; those remain separate, reviewable steps.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

if __package__ in {None, ""}:
    _PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
    if _PROJECT_ROOT not in sys.path:
        sys.path.insert(0, _PROJECT_ROOT)

from scripts.private_single_user_preflight import PreflightConfig, evaluate, load_config


class MigrationGuardError(RuntimeError):
    """Raised before any migration subprocess is allowed to start."""


def guard_private_migration(config: PreflightConfig, *, confirmed: bool) -> None:
    """Validate the operator gate without contacting the database."""

    if not confirmed:
        raise MigrationGuardError(
            "Refusing migration: explicit confirmation is required "
            "(--confirm-private-migration)."
        )

    result = evaluate(config)
    if not result.ok:
        raise MigrationGuardError(
            "Refusing migration: private_single_user_preflight failed: "
            + "; ".join(result.errors)
        )


def run_private_migrations(*, confirmed: bool) -> int:
    """Run the repository migration chain after the private safety gate."""

    config = load_config()
    guard_private_migration(config, confirmed=confirmed)
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=False,
    )
    return completed.returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-private-migration",
        action="store_true",
        help="confirm that the configured database is the approved private target",
    )
    args = parser.parse_args(argv)
    try:
        return run_private_migrations(confirmed=args.confirm_private_migration)
    except MigrationGuardError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
