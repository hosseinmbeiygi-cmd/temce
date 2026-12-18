"""Add nullable owner scope to generated indicator strategies.

Legacy rows remain nullable because their owner cannot be inferred safely.
Authenticated API paths only read rows matching the current user, so legacy
rows are intentionally not exposed through user-scoped endpoints.
"""

from __future__ import annotations

from alembic import op

revision = "0147"
down_revision = "0146"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS generated_strategies "
        "ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.generated_strategies') IS NOT NULL THEN
                CREATE INDEX IF NOT EXISTS ix_generated_strategies_user_id
                ON generated_strategies (user_id);
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_generated_strategies_user_id")
    op.execute("ALTER TABLE IF EXISTS generated_strategies DROP COLUMN IF EXISTS user_id")
