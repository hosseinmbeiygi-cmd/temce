"""Classify Alembic autogenerate output without changing the database.

This module deliberately treats an empty input as ``no_detected_lines`` rather
than as a green schema check.  It is a reporting aid for the existing
``alembic check`` evidence; it never emits DDL or attempts a migration.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "informational_serial_sequence",
        re.compile(r"Detected sequence named .* assuming SERIAL and omitting"),
    ),
    ("type_change", re.compile(r"Detected type change .* on '([^']+)'")),
    (
        "nullable_change",
        re.compile(r"Detected (?:NULL|NOT NULL) on column '([^']+)'"),
    ),
    ("column_comment", re.compile(r"Detected column comment '([^']+)'")),
    ("index_added", re.compile(r"Detected added index '([^']+)'")),
    ("index_changed", re.compile(r"Detected changed index '([^']+)'")),
    ("index_removed", re.compile(r"Detected removed index '([^']+)'")),
    (
        "unique_constraint_added",
        re.compile(r"Detected added unique constraint (?:'([^']+)'|None)"),
    ),
    (
        "unique_constraint_changed",
        re.compile(r"Detected changed unique constraint '([^']+)'"),
    ),
    (
        "unique_constraint_removed",
        re.compile(r"Detected removed unique constraint '([^']+)'"),
    ),
    ("foreign_key_added", re.compile(r"Detected added foreign key.*'([^']+)'")),
    ("foreign_key_removed", re.compile(r"Detected removed foreign key.*'([^']+)'")),
    (
        "table_change",
        re.compile(r"Detected (?:added|removed) table(?: '([^']+)')?"),
    ),
    (
        "column_change",
        re.compile(r"Detected (?:added|removed) column '([^']+)'"),
    ),
)

_HIGH_RISK = {
    "type_change",
    "nullable_change",
    "unique_constraint_added",
    "unique_constraint_changed",
    "unique_constraint_removed",
}
_MEDIUM_RISK = {
    "index_added",
    "index_changed",
    "index_removed",
    "foreign_key_added",
    "foreign_key_removed",
    "table_change",
    "column_change",
}

_MIGRATION_POLICIES = {
    "informational_serial_sequence": (
        "ignore_informational_sequence",
        "SERIAL ownership notice; no schema change is indicated",
    ),
    "type_change": (
        "new_migration_after_data_contract",
        "sample values, precision/rounding policy, and a reversible cast are required",
    ),
    "nullable_change": (
        "new_migration_after_null_scan",
        "null-count and default/backfill policy are required; never force NOT NULL blindly",
    ),
    "column_comment": (
        "metadata_review_only",
        "review documentation intent; do not mix with data or constraint changes",
    ),
    "index_added": (
        "new_migration_after_lock_and_duplicate_preflight",
        "confirm relation size and lock window; use an online index strategy when supported",
    ),
    "index_changed": (
        "new_migration_after_lock_and_query_review",
        "confirm query need, existing index semantics, and a safe replacement plan",
    ),
    "index_removed": (
        "manual_review_before_removal",
        "prove no runtime query or constraint depends on the index",
    ),
    "unique_constraint_added": (
        "new_migration_after_duplicate_preflight",
        "scan duplicates and define a deterministic conflict policy before enforcing uniqueness",
    ),
    "unique_constraint_changed": (
        "manual_constraint_review",
        "compare existing uniqueness semantics and dependent foreign keys",
    ),
    "unique_constraint_removed": (
        "manual_review_before_removal",
        "prove the removal does not weaken an identity or idempotency contract",
    ),
    "foreign_key_added": (
        "new_migration_after_orphan_scan",
        "scan orphan rows and verify delete/update behavior before adding the key",
    ),
    "foreign_key_removed": (
        "manual_review_before_removal",
        "prove the relation is not an authorization or tenant-isolation boundary",
    ),
    "table_change": (
        "manual_relation_review",
        "confirm ownership, views, partitions, and retention policy before DDL",
    ),
    "column_change": (
        "manual_data_contract_review",
        "confirm existing payloads and compatibility before adding or removing a column",
    ),
    "other_detected": (
        "manual_review",
        "unclassified Alembic output must not be auto-applied",
    ),
}


def _classify_line(line: str) -> tuple[str, str | None] | None:
    if "Detected " not in line:
        return None
    for category, pattern in _PATTERNS:
        match = pattern.search(line)
        if match:
            return category, match.group(1) if match.groups() else None
    return "other_detected", None


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def build_migration_plan(report: dict[str, object]) -> list[dict[str, object]]:
    """Turn classified drift into review gates, never executable DDL."""

    categories = report.get("categories")
    if not isinstance(categories, dict):
        return []
    plan: list[dict[str, object]] = []
    for category, count in categories.items():
        policy = _MIGRATION_POLICIES.get(
            category,
            ("manual_review", "unclassified Alembic output must not be auto-applied"),
        )
        plan.append(
            {
                "category": category,
                "count": count,
                "action": policy[0],
                "precondition": policy[1],
                "automatic": False,
            }
        )
    return plan


def classify_alembic_output(output: str) -> dict[str, object]:
    """Return a deterministic, risk-labelled summary of Alembic output."""

    categories: Counter[str] = Counter()
    affected: defaultdict[str, list[str]] = defaultdict(list)
    examples: defaultdict[str, list[str]] = defaultdict(list)

    for raw_line in output.splitlines():
        classified = _classify_line(raw_line)
        if classified is None:
            continue
        category, item = classified
        categories[category] += 1
        if item:
            affected[category].append(item)
        if len(examples[category]) < 3:
            examples[category].append(raw_line.strip())

    total = sum(categories.values())
    informational = categories["informational_serial_sequence"]
    actionable = total - informational
    high = sum(categories[name] for name in _HIGH_RISK)
    medium = sum(categories[name] for name in _MEDIUM_RISK)
    low = categories["column_comment"] + informational
    unknown = categories["other_detected"]

    if total == 0:
        status = "no_detected_lines"
    elif actionable:
        status = "drift_detected"
    else:
        status = "informational_only"

    return {
        "status": status,
        "total_detected": total,
        "actionable_detected": actionable,
        "categories": dict(categories),
        "risk_summary": {
            "high": high,
            "medium": medium,
            "low": low,
            "unknown": unknown,
        },
        "affected": {key: _unique(value) for key, value in affected.items()},
        "examples": dict(examples),
        "migration_plan": build_migration_plan(
            {"categories": dict(categories)}
        ),
        "policy": "report-only; no DDL, DML, backfill, or migration execution",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="captured Alembic output file")
    args = parser.parse_args()
    print(json.dumps(classify_alembic_output(args.input.read_text(encoding="utf-8")), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
