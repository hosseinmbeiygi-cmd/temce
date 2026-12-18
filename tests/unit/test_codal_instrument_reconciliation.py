from __future__ import annotations

from scripts.audit_codal_instrument_reconciliation import (
    build_unique_symbol_repair_candidates,
    summarize_reconciliation,
)


def test_reconciliation_separates_safe_candidates_from_ambiguous_rows() -> None:
    report = summarize_reconciliation(
        records=[
            {"instrument_id": "M-1", "ins_id": None, "symbol": "X"},
            {"instrument_id": "legacy", "ins_id": None, "symbol": "X"},
            {"instrument_id": None, "ins_id": None, "symbol": "Y"},
            {"instrument_id": None, "ins_id": "P-2", "symbol": "unknown"},
            {"instrument_id": None, "ins_id": None, "symbol": "Z"},
        ],
        master_rows=[
            {"id": "M-1", "l18": "X", "brsapi_id": "P-1"},
            {"id": "M-2", "l18": "X", "brsapi_id": "P-2"},
            {"id": "M-3", "l18": "Y", "brsapi_id": "P-3"},
        ],
    )

    assert report == {
        "rows_examined": 5,
        "already_canonical": 1,
        "orphan_existing": 1,
        "exact_provider_candidates": 1,
        "unique_symbol_candidates": 1,
        "ambiguous_symbol_rows": 1,
        "unresolved_rows": 1,
        "repairable_rows": 2,
    }


def test_reconciliation_never_counts_unknown_provider_ids_as_safe() -> None:
    report = summarize_reconciliation(
        records=[{"instrument_id": None, "ins_id": "not-known", "symbol": "Y"}],
        master_rows=[{"id": "M-1", "l18": "Y", "brsapi_id": "P-1"}],
    )

    assert report["exact_provider_candidates"] == 0
    assert report["unique_symbol_candidates"] == 1
    assert report["repairable_rows"] == 1


def test_repair_preview_contains_only_orphan_rows_with_unique_symbol_match() -> None:
    candidates = build_unique_symbol_repair_candidates(
        records=[
            {"id": 10, "instrument_id": "legacy", "ins_id": "unknown", "symbol": "Y"},
            {"id": 11, "instrument_id": "legacy", "ins_id": "unknown", "symbol": "X"},
            {"id": 12, "instrument_id": None, "ins_id": None, "symbol": "Y"},
        ],
        master_rows=[
            {"id": "M-1", "l18": "Y", "brsapi_id": "P-1"},
            {"id": "M-2", "l18": "X", "brsapi_id": "P-2"},
            {"id": "M-3", "l18": "X", "brsapi_id": "P-3"},
        ],
    )

    assert candidates == [
        {
            "row_id": 10,
            "current_instrument_id": "legacy",
            "symbol": "Y",
            "candidate_instrument_id": "M-1",
            "match_type": "unique_symbol",
        }
    ]
