"""Add reviewed additive indexes surfaced by the live schema audit.

This revision intentionally handles only indexes whose columns already exist
and whose absence was observed in the local database. It does not rewrite
legacy numeric types, tighten nullability, change comments, or infer data
ownership. Missing tables are skipped so the migration remains safe across
the supported private snapshots.
"""

from __future__ import annotations

from alembic import op

revision = "0196_additive_scope_indexes"
down_revision = "0195_alert_null_scope_uniqueness"
branch_labels = None
depends_on = None

_INDEXES = (
    ("market_snapshots", "instrument_id", "ix_market_snapshots_instrument_id"),
    ("ml_engineered_features", "instrument_id", "ix_ml_engineered_features_instrument_id"),
    ("pre_buy_reviews", "instrument_id", "ix_pre_buy_reviews_instrument_id"),
    ("pre_buy_sheets", "instrument_id", "ix_pre_buy_sheets_instrument_id"),
    ("queue_analysis_results", "instrument_id", "ix_queue_analysis_results_instrument_id"),
    ("signal_accuracy", "instrument_id", "ix_signal_accuracy_instrument_id"),
    ("quotes", "execution_status", "ix_quotes_execution_status"),
)


def upgrade() -> None:
    for table, column, index in _INDEXES:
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


def downgrade() -> None:
    for _table, _column, index in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS public.{index}")
