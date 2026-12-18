"""Add nullable owner scope to persisted ML registry rows.

Legacy NULL rows remain public/system rows. No ownership is inferred for
existing records.
"""

from __future__ import annotations

from alembic import op

revision = "0149"
down_revision = "0148"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS ml_models "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_models_user_id "
        "ON ml_models (user_id)"
    )
    op.execute(
        "ALTER TABLE IF EXISTS ml_model_versions "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ml_model_versions_user_id "
        "ON ml_model_versions (user_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ml_models_user_id")
    op.execute("ALTER TABLE IF EXISTS ml_models DROP COLUMN IF EXISTS user_id")
    op.execute("DROP INDEX IF EXISTS ix_ml_model_versions_user_id")
    op.execute("ALTER TABLE IF EXISTS ml_model_versions DROP COLUMN IF EXISTS user_id")
