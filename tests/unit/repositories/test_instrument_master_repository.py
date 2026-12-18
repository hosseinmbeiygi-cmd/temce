from __future__ import annotations

from sqlalchemy.dialects import postgresql

from repositories.instrument_master_repository import (
    chunk_instrument_master_rows,
    instrument_master_upsert_statement,
)


def test_instrument_master_upsert_is_idempotent_on_provider_id() -> None:
    statement = instrument_master_upsert_statement(
        [{"id": "BR-1", "l18": "نماد", "brsapi_id": "BR-1", "source": "brsapi"}]
    )
    sql = str(statement.compile(dialect=postgresql.dialect()))

    assert "ON CONFLICT (id) DO UPDATE" in sql
    assert "DROP" not in sql.upper()


def test_instrument_master_rows_are_chunked_under_postgres_parameter_limit() -> None:
    batches = list(chunk_instrument_master_rows([{"id": str(i)} for i in range(5)], batch_size=2))

    assert [len(batch) for batch in batches] == [2, 2, 1]
