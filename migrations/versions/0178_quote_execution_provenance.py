"""Add dated quote execution provenance for fail-closed signal outcomes.

The columns are nullable because historical rows cannot be assigned a queue or
market state without an authoritative dated source.  No legacy value is
inferred or backfilled.
"""

from __future__ import annotations

from alembic import op

revision = "0178_quote_execution_provenance"
down_revision = "0177_proposal_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE quotes ADD COLUMN IF NOT EXISTS market_state VARCHAR(50)")
    op.execute("ALTER TABLE quotes ADD COLUMN IF NOT EXISTS price_lowest_allowed FLOAT")
    op.execute("ALTER TABLE quotes ADD COLUMN IF NOT EXISTS price_highest_allowed FLOAT")
    op.execute("ALTER TABLE quotes ADD COLUMN IF NOT EXISTS execution_status VARCHAR(30)")
    op.execute("ALTER TABLE quotes ADD COLUMN IF NOT EXISTS execution_status_source VARCHAR(100)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_quotes_execution_status_date ON quotes (execution_status, date)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_quotes_execution_status_date")
    op.execute("ALTER TABLE quotes DROP COLUMN IF EXISTS execution_status_source")
    op.execute("ALTER TABLE quotes DROP COLUMN IF EXISTS execution_status")
    op.execute("ALTER TABLE quotes DROP COLUMN IF EXISTS price_highest_allowed")
    op.execute("ALTER TABLE quotes DROP COLUMN IF EXISTS price_lowest_allowed")
    op.execute("ALTER TABLE quotes DROP COLUMN IF EXISTS market_state")
