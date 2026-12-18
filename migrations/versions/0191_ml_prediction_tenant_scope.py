"""Add nullable tenant scope to persisted ML predictions."""

from __future__ import annotations

from alembic import op

revision = "0191_ml_prediction_tenant_scope"
down_revision = "0190_ml_registry_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS ml_predictions "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_predictions_tenant_id "
        "ON ml_predictions (tenant_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ml_predictions_tenant_id")
    op.execute(
        "ALTER TABLE IF EXISTS ml_predictions DROP COLUMN IF EXISTS tenant_id"
    )
