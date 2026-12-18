"""Add optional tenant scope to threshold alerts.

Existing alerts remain unassigned. The API writes and reads alerts through the
trusted active tenant context; no legacy ownership is inferred or backfilled.
Alert history remains reachable only through its tenant-scoped parent alert.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0173_alert_tenant_scope"
down_revision = "0172_paper_trading_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "alerts" not in inspector.get_table_names():
        return
    columns = {item["name"] for item in inspector.get_columns("alerts")}
    if "tenant_id" not in columns:
        op.add_column("alerts", sa.Column("tenant_id", sa.String(50), nullable=True))
    indexes = {item["name"] for item in sa.inspect(bind).get_indexes("alerts")}
    if "ix_alerts_tenant_id" not in indexes:
        op.create_index("ix_alerts_tenant_id", "alerts", ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "alerts" not in inspector.get_table_names():
        return
    indexes = {item["name"] for item in inspector.get_indexes("alerts")}
    if "ix_alerts_tenant_id" in indexes:
        op.drop_index("ix_alerts_tenant_id", table_name="alerts")
    if "tenant_id" in {item["name"] for item in sa.inspect(bind).get_columns("alerts")}:
        op.drop_column("alerts", "tenant_id")
