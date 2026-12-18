from __future__ import annotations

from sqlalchemy.dialects import postgresql

from repositories.instrument_identity_link_repository import (
    chunk_identity_links,
    identity_link_upsert_statement,
)


def test_identity_link_upsert_is_keyed_by_legacy_record() -> None:
    statement = identity_link_upsert_statement(
        [
            {
                "legacy_table": "instruments",
                "legacy_key": "legacy-1",
                "instrument_id": "master-1",
                "match_method": "isin_exact",
                "evidence": {"isin": "ISIN-1"},
                "status": "active",
            }
        ]
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))

    assert "ON CONFLICT (legacy_table, legacy_key)" in sql
    assert "instrument_id" in sql


def test_identity_link_chunks_are_bounded() -> None:
    rows = [{"legacy_key": str(i)} for i in range(5)]

    assert [len(batch) for batch in chunk_identity_links(rows, batch_size=2)] == [2, 2, 1]

