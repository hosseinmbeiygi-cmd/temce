"""Provider-backed synchronization for the canonical instrument registry."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

_IDENTITY_FIELDS = (
    "l18",
    "isin",
    "code_12",
    "code_5",
    "code_4",
    "market",
    "m_board",
    "m_board_id",
    "m_board_code",
    "cs",
    "cs_id",
    "cs_sub",
    "cs_sub_id",
    "state",
)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _as_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed


def _sort_key(row: Mapping[str, Any]) -> tuple[float, int]:
    timestamp = _as_datetime(row.get("fetched_at")) or _as_datetime(row.get("updated_at"))
    if timestamp is None:
        timestamp_value = float("-inf")
    else:
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=UTC)
        timestamp_value = timestamp.timestamp()
    try:
        row_id = int(row.get("id") or 0)
    except (TypeError, ValueError):
        row_id = 0
    return timestamp_value, row_id


def _raw_hash(value: Any) -> str | None:
    if value is None:
        return None
    payload = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _master_row(row: Mapping[str, Any], candidate_count: int, conflicts: list[str]) -> dict[str, Any]:
    ins_id = _text(row.get("ins_id"))
    source_updated_at = _as_datetime(row.get("fetched_at")) or _as_datetime(row.get("updated_at"))
    if source_updated_at is not None and source_updated_at.tzinfo is not None:
        source_updated_at = source_updated_at.astimezone(UTC).replace(tzinfo=None)
    source_row_id = row.get("source_row_id") or row.get("id") or ins_id
    values: dict[str, Any] = {
        "id": ins_id,
        "l18": _text(row.get("symbol")),
        "l30": _text(row.get("name")),
        "l30_en": _text(row.get("name_en")),
        "isin": _text(row.get("isin")),
        "code_12": _text(row.get("code_12")),
        "code_5": _text(row.get("code_5")),
        "code_4": _text(row.get("code_4")),
        "brsapi_id": ins_id,
        "market": _text(row.get("market")),
        "m_board": _text(row.get("board")),
        "m_board_id": _text(row.get("board_id")),
        "m_board_code": _text(row.get("board_code")),
        "cs": _text(row.get("sector")),
        "cs_id": _text(row.get("sector_id")),
        "cs_sub": _text(row.get("sub_sector")),
        "cs_sub_id": _text(row.get("sub_sector_id")),
        "state": _text(row.get("state")),
        "source": "brsapi",
        "source_updated_at": source_updated_at,
        "raw_payload_hash": _raw_hash(row.get("raw_json")),
        "metadata_json": {
            "source_table": "brsapi_symbol_details",
            "source_row_id": source_row_id,
            "candidate_count": candidate_count,
            "conflicting_fields": conflicts,
        },
    }
    values["completeness_status"] = (
        "ambiguous"
        if conflicts
        else "complete"
        if all(values.get(field) for field in _IDENTITY_FIELDS)
        else "partial"
    )
    return values


def attach_existing_instrument_ids(
    records: list[dict[str, Any]],
    canonical_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """Attach only exact, already-known master IDs to provider records.

    ``l18``/symbol text is intentionally not used as a fallback identity. A
    caller must first resolve the provider ``ins_id`` against
    ``instrument_master``; unresolved records remain explicitly unlinked.
    Existing links are preserved so this helper cannot silently overwrite a
    legacy or manually reviewed association.
    """

    known_ids = {str(value).strip() for value in canonical_ids if str(value).strip()}
    for record in records:
        provider_id = _text(record.get("ins_id"))
        existing_id = _text(record.get("instrument_id"))
        if provider_id and provider_id in known_ids and not existing_id:
            record["instrument_id"] = provider_id
    return records


def attach_existing_canonical_refs(
    records: list[dict[str, Any]],
    master_rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Attach exact provider aliases while always storing the master PK.

    ``instrument_master.id`` is the FK target.  ``brsapi_id`` is a provider
    identifier and may differ in future imports, so accepting it must never
    result in writing the provider alias into the canonical FK column.
    Ambiguous aliases remain unlinked and existing non-empty links are kept.
    """

    provider_to_master: dict[str, set[str]] = defaultdict(set)
    for row in master_rows:
        canonical_id = _text(row.get("id"))
        provider_id = _text(row.get("brsapi_id"))
        if not canonical_id:
            continue
        provider_to_master[canonical_id].add(canonical_id)
        if provider_id:
            provider_to_master[provider_id].add(canonical_id)

    for record in records:
        if _text(record.get("instrument_id")):
            continue
        provider_id = _text(record.get("ins_id"))
        candidates = provider_to_master.get(provider_id, set()) if provider_id else set()
        if len(candidates) == 1:
            record["instrument_id"] = next(iter(candidates))
    return records


def resolve_unique_instrument_refs(
    *,
    symbols: Iterable[str],
    provider_ids_by_symbol: Mapping[str, Iterable[str]],
    master_rows: Iterable[Mapping[str, Any]],
) -> dict[str, tuple[str, str]]:
    """Resolve Codal symbol references to canonical master rows only.

    Codal announcements do not reliably carry the TSETMC provider id.  An
    exact provider id from a previously stored snapshot is therefore preferred
    when it identifies one master row.  If no provider id is available, a
    symbol is accepted only when it maps to exactly one master row.  Legacy
    ``instruments`` ids and ambiguous symbol matches are deliberately excluded.

    The returned tuple is ``(provider_id, canonical_instrument_id)``.
    """

    requested = {str(symbol).strip() for symbol in symbols if str(symbol).strip()}
    rows = [
        {
            "id": _text(row.get("id")),
            "l18": _text(row.get("l18")),
            "brsapi_id": _text(row.get("brsapi_id")),
        }
        for row in master_rows
    ]
    rows = [row for row in rows if row["id"] and row["l18"]]
    by_provider_id: dict[str, list[dict[str, str | None]]] = defaultdict(list)
    by_symbol: dict[str, list[dict[str, str | None]]] = defaultdict(list)
    for row in rows:
        symbol = row["l18"]
        if not symbol:
            continue
        by_symbol[symbol].append(row)
        for provider_id in {row["id"], row["brsapi_id"]}:
            if provider_id:
                by_provider_id[provider_id].append(row)

    resolved: dict[str, tuple[str, str]] = {}
    for symbol in requested:
        provider_candidates: list[dict[str, str | None]] = []
        for provider_id in provider_ids_by_symbol.get(symbol, ()):
            normalized = _text(provider_id)
            if normalized:
                provider_candidates.extend(by_provider_id.get(normalized, []))
        unique_provider_rows = {row["id"]: row for row in provider_candidates if row["id"]}
        if len(unique_provider_rows) == 1:
            row = next(iter(unique_provider_rows.values()))
        elif not provider_candidates:
            symbol_rows = {row["id"]: row for row in by_symbol.get(symbol, []) if row["id"]}
            if len(symbol_rows) != 1:
                continue
            row = next(iter(symbol_rows.values()))
        else:
            continue
        resolved[symbol] = (str(row["brsapi_id"] or row["id"]), str(row["id"]))
    return resolved


def prepare_instrument_master_rows(
    source_rows: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Prepare deterministic upsert rows from provider-backed symbol details.

    Rows are grouped by the provider's ``ins_id``.  Only the newest complete
    source record is used; fields are never merged across historical rows.
    Rows without both provider id and symbol are quarantined instead of being
    assigned a guessed identity.
    """

    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    quarantined: list[dict[str, Any]] = []
    for source in source_rows:
        ins_id = _text(source.get("ins_id"))
        symbol = _text(source.get("symbol"))
        if not ins_id or not symbol:
            quarantined.append(
                {"source_row_id": source.get("id"), "reason": "missing_ins_id_or_symbol"}
            )
            continue
        grouped[ins_id].append(source)

    prepared: list[dict[str, Any]] = []
    for _ins_id, candidates in grouped.items():
        newest = max(candidates, key=_sort_key)
        # Source names differ from master names for the fields below.
        aliases = {"l18": "symbol", "m_board": "board", "cs": "sector", "cs_sub": "sub_sector"}
        conflicts = [
            field
            for field in _IDENTITY_FIELDS
            if len({_text(candidate.get(aliases.get(field, field))) for candidate in candidates}) > 1
        ]
        prepared.append(_master_row(newest, len(candidates), conflicts))

    # The master has a uniqueness guarantee for non-empty ISIN.  Refuse to
    # choose between conflicting provider identities rather than violating it.
    by_isin: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in prepared:
        if row["isin"]:
            by_isin[row["isin"]].append(row)
    duplicate_isins = {isin: rows for isin, rows in by_isin.items() if len(rows) > 1}
    if duplicate_isins:
        rejected_ids = {row["id"] for rows in duplicate_isins.values() for row in rows}
        for isin, rows in duplicate_isins.items():
            for row in rows:
                quarantined.append(
                    {
                        "source_row_id": row["metadata_json"]["source_row_id"],
                        "provider_id": row["id"],
                        "isin": isin,
                        "reason": "duplicate_isin_across_provider_ids",
                    }
                )
        prepared = [row for row in prepared if row["id"] not in rejected_ids]

    prepared.sort(key=lambda row: str(row["id"]))
    quarantined.sort(key=lambda row: (str(row.get("provider_id", "")), str(row.get("source_row_id", ""))))
    return prepared, quarantined

