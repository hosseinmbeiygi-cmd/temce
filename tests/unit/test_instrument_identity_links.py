from __future__ import annotations

from services.instrument_identity_links import prepare_instrument_identity_links


def test_identity_links_use_unique_isin_only() -> None:
    prepared, quarantined = prepare_instrument_identity_links(
        legacy_table="instruments",
        legacy_rows=[
            {"id": "legacy-1", "symbol": "AAA", "isin": "ISIN-1"},
            {"id": "legacy-2", "symbol": "BBB", "isin": ""},
        ],
        master_rows=[{"id": "master-1", "l18": "AAA-OLD", "isin": "ISIN-1"}],
    )

    assert [row["legacy_key"] for row in prepared] == ["legacy-1"]
    assert prepared[0]["instrument_id"] == "master-1"
    assert prepared[0]["match_method"] == "isin_exact"
    assert quarantined[0]["reason"] == "missing_isin"


def test_identity_links_quarantine_ambiguous_isin_without_guessing() -> None:
    prepared, quarantined = prepare_instrument_identity_links(
        legacy_table="instruments",
        legacy_rows=[{"id": "legacy-1", "symbol": "AAA", "isin": "ISIN-1"}],
        master_rows=[
            {"id": "master-1", "l18": "AAA", "isin": "ISIN-1"},
            {"id": "master-2", "l18": "AAA-2", "isin": "ISIN-1"},
        ],
    )

    assert prepared == []
    assert quarantined[0]["reason"] == "ambiguous_isin"

