"""Pure preparation logic for legacy-to-canonical instrument links."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any


def _clean(value: Any) -> str:
    return str(value or "").strip()


def prepare_instrument_identity_links(
    *,
    legacy_table: str,
    legacy_rows: Iterable[Mapping[str, Any]],
    master_rows: Iterable[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Prepare only exact, unique ISIN links; never use symbol-only matches."""

    by_isin: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for master in master_rows:
        isin = _clean(master.get("isin"))
        if isin:
            by_isin[isin].append(master)

    prepared: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    for legacy in legacy_rows:
        legacy_key = _clean(legacy.get("id"))
        isin = _clean(legacy.get("isin"))
        if not legacy_key:
            quarantined.append({"reason": "missing_legacy_key", "row": dict(legacy)})
            continue
        if not isin:
            quarantined.append(
                {"reason": "missing_isin", "legacy_key": legacy_key, "symbol": _clean(legacy.get("symbol"))}
            )
            continue
        matches = by_isin.get(isin, [])
        if len(matches) != 1:
            quarantined.append(
                {
                    "reason": "ambiguous_isin" if matches else "unknown_isin",
                    "legacy_key": legacy_key,
                    "isin": isin,
                    "candidate_count": len(matches),
                }
            )
            continue
        master = matches[0]
        prepared.append(
            {
                "legacy_table": legacy_table,
                "legacy_key": legacy_key,
                "instrument_id": _clean(master.get("id")),
                "match_method": "isin_exact",
                "evidence": {
                    "legacy_symbol": _clean(legacy.get("symbol")),
                    "master_l18": _clean(master.get("l18")),
                    "isin": isin,
                },
                "status": "active",
            }
        )
    return prepared, quarantined


__all__ = ["prepare_instrument_identity_links"]

