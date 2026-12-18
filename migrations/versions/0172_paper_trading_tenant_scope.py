"""Add optional tenant scope to paper-trading rows.

Existing rows remain nullable and are not assigned to a tenant. API services
write and read them with the trusted tenant context; system maintenance may
continue to process legacy/system rows without a tenant.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0172_paper_trading_tenant_scope"
down_revision = "0171_job_run_owner_scope"
branch_labels = None
depends_on = None

_TABLES = (
    "paper_signal_snapshots",
    "paper_trades",
    "paper_equity_history",
)


def _table_exists(inspector: sa.Inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def _columns(inspector: sa.Inspector, table: str) -> set[str]:
    return {item["name"] for item in inspector.get_columns(table)}


def _indexes(inspector: sa.Inspector, table: str) -> set[str]:
    return {item["name"] for item in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in _TABLES:
        if not _table_exists(inspector, table):
            continue
        if "tenant_id" not in _columns(inspector, table):
            op.add_column(table, sa.Column("tenant_id", sa.String(50), nullable=True))
        inspector = sa.inspect(bind)
        if f"ix_{table}_tenant_id" not in _indexes(inspector, table):
            op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table in reversed(_TABLES):
        if not _table_exists(inspector, table):
            continue
        indexes = _indexes(inspector, table)
        index_name = f"ix_{table}_tenant_id"
        if index_name in indexes:
            op.drop_index(index_name, table_name=table)
        inspector = sa.inspect(bind)
        if "tenant_id" in _columns(inspector, table):
            op.drop_column(table, "tenant_id")
