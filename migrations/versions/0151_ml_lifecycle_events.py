"""Add durable audit events for ML lifecycle and drift observations."""

from __future__ import annotations

from alembic import op

revision = "0151"
down_revision = "0150"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ml_model_lifecycle_events (
            id VARCHAR(50) PRIMARY KEY,
            model_version_id VARCHAR(50) NOT NULL,
            model_id VARCHAR(50) NOT NULL,
            owner_id VARCHAR(50) NULL,
            actor_id VARCHAR(50) NOT NULL,
            action VARCHAR(32) NOT NULL,
            from_stage VARCHAR(20) NULL,
            to_stage VARCHAR(20) NULL,
            reason TEXT NOT NULL,
            metrics_json TEXT NULL,
            drift_score DOUBLE PRECISION NULL,
            created_at TIMESTAMP NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_ml_model_lifecycle_events_owner_id
        ON ml_model_lifecycle_events (owner_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_ml_model_lifecycle_events_model_version_id
        ON ml_model_lifecycle_events (model_version_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_ml_model_lifecycle_events_action
        ON ml_model_lifecycle_events (action)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ml_model_lifecycle_events_action")
    op.execute("DROP INDEX IF EXISTS ix_ml_model_lifecycle_events_model_version_id")
    op.execute("DROP INDEX IF EXISTS ix_ml_model_lifecycle_events_owner_id")
    op.execute("DROP TABLE IF EXISTS ml_model_lifecycle_events")
