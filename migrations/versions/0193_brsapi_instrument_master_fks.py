"""Add deferred canonical FK contracts to BrsApi data tables.

The existing ``instrument_id`` columns were introduced before the canonical
``instrument_master`` registry and may contain legacy values.  This revision
therefore adds nullable foreign keys as ``NOT VALID``: existing rows are not
rewritten or rejected during rollout, while new non-null links must resolve to
the canonical registry.  Validation and any exact legacy reconciliation are a
separate operator-approved step.
"""

from __future__ import annotations

import hashlib

from alembic import op

revision = "0193_brsapi_instrument_master_fks"
down_revision = "0192_tabdeal_tenant_scope"
branch_labels = None
depends_on = None


CANONICAL_BRSAPI_TABLES = (
    "brsapi_candlesticks",
    "brsapi_codal_announcements",
    "brsapi_codal_attachments",
    "brsapi_commodity_prices",
    "brsapi_crypto_daily_history",
    "brsapi_crypto_prices",
    "brsapi_currency_24h",
    "brsapi_currency_prices",
    "brsapi_gold_24h",
    "brsapi_gold_coin_history",
    "brsapi_gold_coin_prices",
    "brsapi_gold_currency_pro_daily_history",
    "brsapi_gold_currency_pro_history_24h",
    "brsapi_gold_currency_pro_prices",
    "brsapi_historical_daily",
    "brsapi_historical_real_legal",
    "brsapi_ime_certificates",
    "brsapi_ime_funds",
    "brsapi_ime_futures",
    "brsapi_ime_options",
    "brsapi_ime_physical_trades",
    "brsapi_index_values",
    "brsapi_intraday_trades",
    "brsapi_nav_records",
    "brsapi_option_snapshots",
    "brsapi_shareholder_records",
    "brsapi_symbol_details",
    "brsapi_symbol_snapshots",
)


def _constraint_name(table: str) -> str:
    digest = hashlib.sha1(table.encode("ascii"), usedforsecurity=False).hexdigest()[:10]
    return f"fk_{digest}_brsapi_im"


def upgrade() -> None:
    for table in CANONICAL_BRSAPI_TABLES:
        constraint = _constraint_name(table)
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL
                   AND to_regclass('public.instrument_master') IS NOT NULL
                   AND EXISTS (
                       SELECT 1
                       FROM information_schema.columns
                       WHERE table_schema = 'public'
                         AND table_name = '{table}'
                         AND column_name = 'instrument_id'
                   )
                   AND NOT EXISTS (
                       SELECT 1
                       FROM pg_constraint
                       WHERE conname = '{constraint}'
                   )
                THEN
                    EXECUTE 'ALTER TABLE public.{table} '
                            'ADD CONSTRAINT {constraint} '
                            'FOREIGN KEY (instrument_id) '
                            'REFERENCES public.instrument_master(id) NOT VALID';
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for table in reversed(CANONICAL_BRSAPI_TABLES):
        op.execute(
            f"ALTER TABLE IF EXISTS public.{table} "
            f"DROP CONSTRAINT IF EXISTS {_constraint_name(table)}"
        )
