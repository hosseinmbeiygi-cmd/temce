"""Read-only projection decisions for independently verified Codal identities.

This module does not read archive rows, establish their origin, query the
database, or write reports. Callers must verify proof separately and pass all
canonical rows matching either the exact serial or exact tracking number.
An unmatched result is not authorization to insert a row.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

_SERIAL = re.compile(r"[A-Za-z0-9+=/_-]{6,160}\Z")


@dataclass(frozen=True, slots=True)
class VerifiedOfficialFiling:
    """Already verified official evidence; never construct from provider JSON."""

    archive_id: int
    serial: str
    instrument_id: str
    tracking: str


@dataclass(frozen=True, slots=True)
class CanonicalFiling:
    canonical_id: str
    serial: str
    instrument_id: str
    tracking: str | None


@dataclass(frozen=True, slots=True)
class ProjectionDecision:
    archive_id: int
    status: Literal["matched", "conflict", "unmatched"]
    canonical_id: str | None = None


def _nonempty_exact(value: str) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def assess_projection(
    filing: VerifiedOfficialFiling, candidates: Sequence[CanonicalFiling]
) -> ProjectionDecision:
    """Keep an existing exact public ID, or hold without choosing a row."""
    if (
        type(filing.archive_id) is not int
        or filing.archive_id <= 0
        or not isinstance(filing.serial, str)
        or _SERIAL.fullmatch(filing.serial) is None
        or not _nonempty_exact(filing.instrument_id)
        or not _nonempty_exact(filing.tracking)
    ):
        raise ValueError("incomplete verified Codal identity")

    related = [
        row
        for row in candidates
        if row.serial == filing.serial or row.tracking == filing.tracking
    ]
    if not related:
        return ProjectionDecision(filing.archive_id, "unmatched")
    if len(related) != 1:
        return ProjectionDecision(filing.archive_id, "conflict")

    row = related[0]
    if (
        row.serial != filing.serial
        or row.instrument_id != filing.instrument_id
        or (row.tracking is not None and row.tracking != filing.tracking)
        or not _nonempty_exact(row.canonical_id)
    ):
        return ProjectionDecision(filing.archive_id, "conflict")
    return ProjectionDecision(filing.archive_id, "matched", row.canonical_id)
