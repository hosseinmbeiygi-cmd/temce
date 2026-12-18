"""Record the as-of time of quote execution provenance.

This prevents a later Symbol.php detail snapshot from being mistaken for
evidence available at the time of an earlier market quote.
"""

from __future__ import annotations

from alembic import op

revision = "0179_quote_execution_source_time"
down_revision = "0178_quote_execution_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE quotes ADD COLUMN IF NOT EXISTS execution_status_at TIMESTAMP")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_quotes_execution_status_at "
        "ON quotes (execution_status_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_quotes_execution_status_at")
    op.execute("ALTER TABLE quotes DROP COLUMN IF EXISTS execution_status_at")
