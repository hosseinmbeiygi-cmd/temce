"""Add source-owned regulatory fund registry snapshots.

This is additive only. It does not alter the legacy ``funds`` table and does
not infer a ticker from a fund name. A later, separately verified identity
link may populate ``symbol``/``instrument_id``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0199_fund_registry_snapshot"
down_revision = "0198_safe_brsapi_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fund_registry",
        sa.Column("registration_no", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=50), nullable=True),
        sa.Column("instrument_id", sa.String(length=50), nullable=True),
        sa.Column("fund_name", sa.String(length=300), nullable=False),
        sa.Column("fund_name_en", sa.String(length=300), nullable=True),
        sa.Column("fund_type", sa.String(length=30), nullable=True),
        sa.Column("nav_redemption", sa.Double(), nullable=True),
        sa.Column("nav_subscription", sa.Double(), nullable=True),
        sa.Column("net_asset", sa.Double(), nullable=True),
        sa.Column("units", sa.BigInteger(), nullable=True),
        sa.Column("record_date", sa.Date(), nullable=True),
        sa.Column("initiation_date", sa.Date(), nullable=True),
        sa.Column("manager", sa.String(length=300), nullable=True),
        sa.Column("custodian", sa.String(length=300), nullable=True),
        sa.Column("guarantor", sa.String(length=300), nullable=True),
        sa.Column("portfolio_stock_pct", sa.Double(), nullable=True),
        sa.Column("portfolio_bond_pct", sa.Double(), nullable=True),
        sa.Column("portfolio_cash_pct", sa.Double(), nullable=True),
        sa.Column("return_30d_pct", sa.Double(), nullable=True),
        sa.Column("return_90d_pct", sa.Double(), nullable=True),
        sa.Column("return_365d_pct", sa.Double(), nullable=True),
        sa.Column("estimated_earning_rate", sa.Double(), nullable=True),
        sa.Column("website", sa.String(length=500), nullable=True),
        sa.Column("source", sa.String(length=40), nullable=False, server_default="fund_registry_csv"),
        sa.Column("raw_payload", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["instrument_id"], ["instrument_master.id"]),
        sa.PrimaryKeyConstraint("registration_no"),
    )
    op.create_index("ix_fund_registry_symbol", "fund_registry", ["symbol"])
    op.create_index("ix_fund_registry_record_date", "fund_registry", ["record_date"])


def downgrade() -> None:
    op.drop_index("ix_fund_registry_record_date", table_name="fund_registry")
    op.drop_index("ix_fund_registry_symbol", table_name="fund_registry")
    op.drop_table("fund_registry")
