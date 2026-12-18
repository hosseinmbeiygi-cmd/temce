"""Add nullable tenant scope to ML training runs."""

from __future__ import annotations

from alembic import op

revision = "0189_ml_training_run_tenant_scope"
down_revision = "0188_gold_position_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS ml_training_runs "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_training_runs_tenant_id "
        "ON ml_training_runs (tenant_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ml_training_runs_tenant_id")
    op.execute(
        "ALTER TABLE IF EXISTS ml_training_runs DROP COLUMN IF EXISTS tenant_id"
    )
