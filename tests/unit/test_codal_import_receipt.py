from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from services.codal_import_receipt import bind_inserted_rows


def test_importer_uses_exact_persisted_primary_key_and_digest() -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "import_local_codal_verified_links.py"
    source = path.read_text(encoding="utf-8")
    assert "returning id,tracing_no,instrument_id,gregorian_date,content_hash" in source
    assert "bind_inserted_rows(candidates, out)" in source


DAY = date(2026, 12, 6)
HASH = "9" * 64
OTHER = "e" * 64


def candidate(serial="Example==", code="000123", hash_value=HASH):
    return {
        "serial": serial,
        "tracing_no": "00077",
        "instrument_id": code,
        "gregorian_date": DAY,
        "content_hash": hash_value,
    }


def test_exact_readback_binds_immutable_id() -> None:
    (receipt,) = bind_inserted_rows([candidate()], [(27, "00077", "000123", DAY, HASH)])
    assert (receipt.archive_id, receipt.serial, receipt.tracking, receipt.instrument_id) == (
        27,
        "Example==",
        "00077",
        "000123",
    )


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [(27, "00077", "000123", DAY, OTHER)],
        [(27, "77", "000123", DAY, HASH)],
        [(27, "00077", "123", DAY, HASH)],
        [(27, "00077", "000123", date(2026, 12, 5), HASH)],
        [(True, "00077", "000123", DAY, HASH)],
        [(0, "00077", "000123", DAY, HASH)],
        [(27, "00077", "000123", DAY, HASH)] * 2,
    ],
)
def test_inexact_readbacks_are_rejected(rows) -> None:
    with pytest.raises(ValueError, match="append verification"):
        bind_inserted_rows([candidate()], rows)


def test_different_candidate_rows_cannot_share_same_archive_id() -> None:
    a = candidate()
    b = {**candidate("Other==", "456", OTHER), "tracing_no": "81"}
    with pytest.raises(ValueError, match="append verification"):
        bind_inserted_rows([a, b], [(27, "00077", "000123", DAY, HASH), (27, "81", "456", DAY, OTHER)])


def test_returning_order_does_not_affect_receipt_mapping() -> None:
    a = candidate()
    b = {**candidate("Other==", "456", OTHER), "tracing_no": "81"}
    matched = bind_inserted_rows([a, b], [(28, "81", "456", DAY, OTHER), (27, "00077", "000123", DAY, HASH)])
    assert [(proof.archive_id, proof.serial) for proof in matched] == [(27, "Example=="), (28, "Other==")]
