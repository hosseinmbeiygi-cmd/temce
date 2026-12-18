"""Add only safe, additive BrsApi indexes and idempotency guards.

This revision deliberately does not rewrite legacy types/nullability/comments.
Those differences require a table-by-table data contract and a separate
backfill window.  Unique constraints are created only when the live table has
no duplicate key; otherwise the migration remains successful and leaves the
case in the drift report for explicit remediation.
"""

from __future__ import annotations

from alembic import op


revision = "0198_safe_brsapi_indexes"
down_revision = "0197_safe_token_and_mapping_uniqueness"
branch_labels = None
depends_on = None


_INDEXES = (
    ("brsapi_daily_usage", "updated_at", "ix_brsapi_daily_usage_updated_at"),
    ("brsapi_crypto_daily_history", "symbol", "ix_brsapi_crypto_daily_history_symbol"),
    ("brsapi_index_values", "date", "ix_brsapi_index_values_date"),
    ("brsapi_index_values", "name", "ix_brsapi_index_values_name"),
    ("brsapi_intraday_trades", "gregorian_date", "ix_brsapi_intraday_trades_gregorian_date"),
    ("brsapi_intraday_trades", "source_key", "ix_brsapi_intraday_trades_source_key"),
    ("brsapi_intraday_trades", "symbol", "ix_brsapi_intraday_trades_symbol"),
    ("brsapi_intraday_trades", "trade_date", "ix_brsapi_intraday_trades_trade_date"),
    ("brsapi_symbol_details", "isin", "ix_brsapi_symbol_details_isin"),
    ("brsapi_symbol_details", "symbol", "ix_brsapi_symbol_details_symbol"),
    ("brsapi_symbol_snapshots", "created_at", "ix_brsapi_symbol_snapshots_created_at"),
    ("brsapi_symbol_snapshots", "fetched_at", "ix_brsapi_symbol_snapshots_fetched_at"),
    ("brsapi_symbol_snapshots", "isin", "ix_brsapi_symbol_snapshots_isin"),
    ("brsapi_symbol_snapshots", "symbol", "ix_brsapi_symbol_snapshots_symbol"),
)


def _add_index_if_present(table: str, column: str, index: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL
               AND EXISTS (
                   SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public'
                     AND table_name = '{table}'
                     AND column_name = '{column}'
               )
            THEN
                EXECUTE 'CREATE INDEX IF NOT EXISTS {index} '
                        'ON public.{table} ({column})';
            END IF;
        END $$;
        """
    )


def _add_unique_if_clean(
    *, table: str, name: str, columns: tuple[str, ...]
) -> None:
    column_sql = ", ".join(columns)
    column_exists = " AND ".join(
        f"EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
        f"AND table_name = '{table}' AND column_name = '{column}')"
        for column in columns
    )
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL
               AND {column_exists}
               AND to_regclass('public.{name}') IS NULL
               AND NOT EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = '{name}'
                     AND conrelid = 'public.{table}'::regclass
               )
               AND NOT EXISTS (
                   SELECT 1 FROM public.{table}
                   GROUP BY {column_sql}
                   HAVING count(*) > 1
               )
            THEN
                EXECUTE 'ALTER TABLE public.{table} '
                        'ADD CONSTRAINT {name} UNIQUE ({column_sql})';
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    # This revision is intentionally safe to attempt while ingestion is live:
    # a busy hypertable must fail fast and roll back rather than waiting on a
    # table lock.  The operator can retry during a quiet maintenance window.
    op.execute("SET LOCAL lock_timeout = '2s'")
    op.execute("SET LOCAL statement_timeout = '30s'")

    for table, column, index in _INDEXES:
        _add_index_if_present(table, column, index)

    _add_unique_if_clean(
        table="brsapi_candlesticks",
        name="uq_candle_symbol_date_time_type",
        columns=("symbol", "date", "time", "candle_type"),
    )
    _add_unique_if_clean(
        table="brsapi_gold_coin_history",
        name="uq_gold_coin_hist_sym_date",
        columns=("symbol", "date"),
    )
    _add_unique_if_clean(
        table="brsapi_gold_currency_pro_daily_history",
        name="uq_pro_daily_sym_date",
        columns=("symbol", "date"),
    )
    _add_unique_if_clean(
        table="brsapi_intraday_trades",
        name="uq_intraday_source_key",
        columns=("source_key", "gregorian_date"),
    )


def downgrade() -> None:
    for name, table in (
        ("uq_intraday_source_key", "brsapi_intraday_trades"),
        ("uq_pro_daily_sym_date", "brsapi_gold_currency_pro_daily_history"),
        ("uq_gold_coin_hist_sym_date", "brsapi_gold_coin_history"),
        ("uq_candle_symbol_date_time_type", "brsapi_candlesticks"),
    ):
        op.execute(
            f"ALTER TABLE IF EXISTS public.{table} "
            f"DROP CONSTRAINT IF EXISTS {name}"
        )
    for _table, _column, index in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS public.{index}")
