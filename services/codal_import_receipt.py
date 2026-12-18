"""Bind independently verified importer candidates to same-transaction readback.

Only the trusted archive importer should supply candidates, after page,
publication, issuer and instrument checks. This is not a persisted trust
marker and is not proof for a vendor row or historical backfill.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from services.codal_projection_plan import VerifiedOfficialFiling

_RowIdentity = tuple[str, str, date, str]
_ReadbackRow = tuple[int, str, str, date, str]
_HASH = re.compile(r"[0-9a-f]{64}")
_SERIAL = re.compile(r"[A-Za-z0-9+=/_-]{6,160}")
_ERROR = "append verification mismatch; rolled back"


def _exact(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _identity(tracking: str, code: str, day: date, digest: str) -> _RowIdentity:
    if (
        not _exact(tracking)
        or not _exact(code)
        or type(day) is not date
        or not isinstance(digest, str)
        or _HASH.fullmatch(digest) is None
    ):
        raise ValueError(_ERROR)
    return tracking, code, day, digest


def bind_inserted_rows(
    candidates: Sequence[Mapping[str, Any]], readback: Sequence[_ReadbackRow]
) -> tuple[VerifiedOfficialFiling, ...]:
    """Require a bijection with positive distinct immutable IDs; never guess."""
    if len(candidates) != len(readback):
        raise ValueError(_ERROR)

    expected: dict[_RowIdentity, str] = {}
    serials: set[str] = set()
    trackings: set[str] = set()
    for candidate in candidates:
        key = _identity(
            candidate.get("tracing_no"),
            candidate.get("instrument_id"),
            candidate.get("gregorian_date"),
            candidate.get("content_hash"),
        )
        serial = candidate.get("serial")
        tracking = key[0]
        if (
            not isinstance(serial, str)
            or _SERIAL.fullmatch(serial) is None
            or serial in serials
            or tracking in trackings
        ):
            raise ValueError(_ERROR)
        serials.add(serial)
        trackings.add(tracking)
        expected[key] = serial

    inserted: dict[_RowIdentity, int] = {}
    ids: set[int] = set()
    for archive_id, tracking, code, day, digest in readback:
        key = _identity(tracking, code, day, digest)
        if (
            type(archive_id) is not int
            or archive_id <= 0
            or archive_id in ids
            or key in inserted
            or key not in expected
        ):
            raise ValueError(_ERROR)
        ids.add(archive_id)
        inserted[key] = archive_id

    return tuple(VerifiedOfficialFiling(inserted[key], serial, key[1], key[0]) for key, serial in expected.items())
