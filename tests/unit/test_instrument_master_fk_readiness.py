from __future__ import annotations

import pytest

from scripts.check_instrument_master_fk_readiness import (
    quote_identifier,
    summarize_chunk_rows,
    summarize_link_rows,
)


def test_quote_identifier_accepts_catalog_names_only() -> None:
    assert quote_identifier("brsapi_symbol_snapshots") == '"brsapi_symbol_snapshots"'

    with pytest.raises(ValueError):
        quote_identifier('symbols; DROP TABLE instrument_master')


def test_summarize_link_rows_is_not_ready_when_orphans_exist() -> None:
    report = summarize_link_rows(
        [
            {"table": "a", "null_count": 4, "matched_count": 3, "orphan_count": 1},
            {"table": "b", "null_count": 2, "matched_count": 0, "orphan_count": 0},
        ]
    )

    assert report == {
        "tables_checked": 2,
        "tables_unchecked": 0,
        "null_links": 6,
        "matched_links": 3,
        "orphan_links": 1,
        "ready_for_validation": False,
    }


def test_summarize_link_rows_is_ready_when_all_non_null_links_match() -> None:
    report = summarize_link_rows(
        [{"table": "a", "null_count": 0, "matched_count": 7, "orphan_count": 0}]
    )

    assert report["ready_for_validation"] is True
    assert report["orphan_links"] == 0


def test_summarize_link_rows_is_not_ready_when_a_table_could_not_be_checked() -> None:
    report = summarize_link_rows(
        [{"table": "a", "status": "timeout", "null_count": None}]
    )

    assert report["ready_for_validation"] is False
    assert report["tables_unchecked"] == 1


def test_summarize_chunk_rows_keeps_partial_hypertable_audit_fail_closed() -> None:
    report = summarize_chunk_rows(
        [
            {
                "chunk": "_hyper_35_1_chunk",
                "status": "ok",
                "null_count": 4,
                "matched_count": 5,
                "orphan_count": 0,
            },
            {
                "chunk": "_hyper_35_2_chunk",
                "status": "timeout",
                "null_count": None,
                "matched_count": None,
                "orphan_count": None,
            },
        ]
    )

    assert report == {
        "chunks_checked": 2,
        "chunks_unchecked": 1,
        "null_links": 4,
        "matched_links": 5,
        "orphan_links": 0,
        "ready_for_validation": False,
    }
