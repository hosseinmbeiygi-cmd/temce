"""Bounded, provider-independent preview for previously verified Codal receipts.

This adapter establishes neither origin nor canonical visibility. It performs
no archive I/O, database access, network requests, subprocess launches or
writes. Its caller supplies one in-memory candidate lookup whose predicate is
the exact serial OR the exact tracking value. A decision never authorizes
insertion, identity migration or a replay over rows outside the explicit IDs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import Literal, TypeVar

from services.codal_projection_plan import (
    CanonicalFiling,
    VerifiedOfficialFiling,
    assess_projection,
)

MAX_PREVIEW_ARCHIVE_IDS = 100
MAX_VERIFIED_RECEIPTS = 100
MAX_LOOKUP_CANDIDATES = 100
_MAX_ARCHIVE_ID = 2**63 - 1
_MAX_STORED_ID_LENGTH = 50
_MAX_SERIAL_LENGTH = 160
_T = TypeVar("_T")
PreviewStatus = Literal["matched", "conflict", "unmatched", "absent_receipt", "lookup_failed"]


@dataclass(frozen=True, slots=True)
class VerifiedProjectionPreview:
    archive_id: int
    status: PreviewStatus
    canonical_id: str | None = None


def _snapshot(items: Sequence[_T], limit: int) -> tuple[_T, ...]:
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes, bytearray)):
        raise ValueError("Codal preview requires a bounded sequence")
    try:
        size = len(items)
        if size <= limit:
            snapshot = tuple(islice(iter(items), limit + 1))
            if len(snapshot) == size:
                return snapshot
    except Exception:
        raise ValueError("Invalid Codal preview sequence") from None
    raise ValueError("Exceeded or inconsistent Codal preview sequence bounds")


def _valid_archive_id(value: object) -> bool:
    return type(value) is int and 0 < value <= _MAX_ARCHIVE_ID


def _exact_text(value: object, max_length: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_length
        and value == value.strip()
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
    )


def _is_stored_identity(value: str) -> bool:
    return _exact_text(value, _MAX_STORED_ID_LENGTH) and bool(value.strip("0"))


def _verify_candidate(row: CanonicalFiling, receipt: VerifiedOfficialFiling) -> bool:
    return (
        type(row) is CanonicalFiling
        and _is_stored_identity(row.canonical_id)
        and _exact_text(row.serial, _MAX_SERIAL_LENGTH)
        and _is_stored_identity(row.instrument_id)
        and (row.tracking is None or _is_stored_identity(row.tracking))
        and (row.serial == receipt.serial or row.tracking == receipt.tracking)
    )


def preview_verified_projection(
    requested_archive_ids: Sequence[int],
    verified_receipts: Sequence[VerifiedOfficialFiling],
    find_exact_candidates: Callable[[str, str], Iterable[CanonicalFiling]],
) -> tuple[VerifiedProjectionPreview, ...]:
    """Preview only explicit immutable IDs, preserving request order.

    Receipts must come from a trusted, independent verifier. The typed shape
    is not itself provenance and raw provider payloads are not accepted.
    Missing receipt, missing canonical candidate, conflicting identities and
    lookup failure are distinct. Output never includes receipt fields.
    """
    ids = _snapshot(requested_archive_ids, MAX_PREVIEW_ARCHIVE_IDS)
    receipts = _snapshot(verified_receipts, MAX_VERIFIED_RECEIPTS)
    if not callable(find_exact_candidates):
        raise ValueError("Invalid Codal preview lookup")
    if any(not _valid_archive_id(value) for value in ids) or len(set(ids)) != len(ids):
        raise ValueError("Invalid or repeated Codal preview archive identifier")

    by_id: dict[int, VerifiedOfficialFiling] = {}
    for receipt in receipts:
        if (
            type(receipt) is not VerifiedOfficialFiling
            or not _valid_archive_id(receipt.archive_id)
            or receipt.archive_id in by_id
            or not _is_stored_identity(receipt.instrument_id)
            or not _is_stored_identity(receipt.tracking)
        ):
            raise ValueError("Invalid or repeated Codal preview receipt")
        # Reuse projection plan's exact serial and required-identity validation.
        assess_projection(receipt, ())
        by_id[receipt.archive_id] = receipt

    serials = Counter(receipt.serial for receipt in receipts)
    trackings = Counter(receipt.tracking for receipt in receipts)
    preview: list[VerifiedProjectionPreview] = []
    for archive_id in ids:
        receipt = by_id.get(archive_id)
        if receipt is None:
            preview.append(VerifiedProjectionPreview(archive_id, "absent_receipt"))
            continue
        if serials[receipt.serial] > 1 or trackings[receipt.tracking] > 1:
            preview.append(VerifiedProjectionPreview(archive_id, "conflict"))
            continue
        try:
            rows = list(islice(find_exact_candidates(receipt.serial, receipt.tracking), MAX_LOOKUP_CANDIDATES + 1))
        except Exception:
            preview.append(VerifiedProjectionPreview(archive_id, "lookup_failed"))
            continue
        if len(rows) > MAX_LOOKUP_CANDIDATES or any(not _verify_candidate(row, receipt) for row in rows):
            preview.append(VerifiedProjectionPreview(archive_id, "conflict"))
            continue
        result = assess_projection(receipt, rows)
        preview.append(VerifiedProjectionPreview(archive_id, result.status, result.canonical_id))

    # A correct canonical lookup cannot return one immutable public ID for
    # separate receipt identities. Hold both if the adapter encounters this.
    matched = Counter(row.canonical_id for row in preview if row.status == "matched")
    return tuple(
        VerifiedProjectionPreview(row.archive_id, "conflict") if matched[row.canonical_id] > 1 else row
        for row in preview
    )

