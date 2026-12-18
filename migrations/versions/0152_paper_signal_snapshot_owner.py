"""Add owner scope to paper signal snapshots."""

from __future__ import annotations

from alembic import op

revision = "0152"
down_revision = "0151"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE paper_signal_snapshots
        ADD COLUMN IF NOT EXISTS user_id VARCHAR(50) NULL
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_paper_signal_snapshots_user_id
        ON paper_signal_snapshots (user_id)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_paper_signal_snapshots_user_id")
    op.execute(
        """
        ALTER TABLE paper_signal_snapshots
        DROP COLUMN IF EXISTS user_id
        """
    )
