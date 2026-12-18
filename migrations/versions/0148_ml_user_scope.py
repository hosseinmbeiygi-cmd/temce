"""Add owner scope to persisted ML runs and predictions.

Legacy rows remain nullable because ownership cannot be inferred safely.
Authenticated user paths only return rows matching the current owner.
"""

from __future__ import annotations

from alembic import op

revision = "0148"
down_revision = "0147"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS ml_predictions "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_predictions_user_id "
        "ON ml_predictions (user_id)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS ml_training_runs "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_training_runs_user_id "
        "ON ml_training_runs (user_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ml_predictions_user_id")
    op.execute("ALTER TABLE IF EXISTS ml_predictions DROP COLUMN IF EXISTS user_id")
    op.execute("DROP INDEX IF EXISTS ix_ml_training_runs_user_id")
    op.execute("ALTER TABLE IF EXISTS ml_training_runs DROP COLUMN IF EXISTS user_id")
