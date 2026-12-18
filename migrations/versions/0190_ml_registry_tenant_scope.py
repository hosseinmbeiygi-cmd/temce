"""Add nullable tenant scope to ML registry and lifecycle rows."""

from __future__ import annotations

from alembic import op

revision = "0190_ml_registry_tenant_scope"
down_revision = "0189_ml_training_run_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("ml_models", "ml_model_versions", "ml_model_lifecycle_events"):
        op.execute(
            f"ALTER TABLE IF EXISTS {table} "
            "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
        )
        op.execute(
            f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id "
            f"ON {table} (tenant_id)"
        )


def downgrade() -> None:
    for table in ("ml_model_lifecycle_events", "ml_model_versions", "ml_models"):
        op.execute(f"DROP INDEX IF EXISTS ix_{table}_tenant_id")
        op.execute(
            f"ALTER TABLE IF EXISTS {table} DROP COLUMN IF EXISTS tenant_id"
        )
