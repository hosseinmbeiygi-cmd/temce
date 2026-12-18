from __future__ import annotations

from migrations.alembic_compat import rewrite_partitioned_intraday_unique_index


def test_intraday_unique_index_includes_timescale_partition_column() -> None:
    statement = (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_brsapi_intraday_source_key "
        "ON brsapi_intraday_trades (source_key)"
    )

    rewritten = rewrite_partitioned_intraday_unique_index(statement)

    assert "(source_key, gregorian_date)" in rewritten


def test_unrelated_sql_is_unchanged() -> None:
    statement = "CREATE INDEX IF NOT EXISTS ix_symbols_symbol ON symbols (symbol)"

    assert rewrite_partitioned_intraday_unique_index(statement) == statement
