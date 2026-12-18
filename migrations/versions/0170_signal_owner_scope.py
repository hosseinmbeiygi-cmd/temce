"""Add optional owner and tenant scope to user-created signals.

Existing rows remain shared reference-market signals (NULL scope). No legacy
owner is inferred or backfilled.
"""

from __future__ import annotations

from alembic import op

revision = "0170"
down_revision = "0169"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS owner_id VARCHAR(50) NULL")
    op.execute("ALTER TABLE signals ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL")
    op.execute("CREATE INDEX IF NOT EXISTS ix_signals_owner_id ON signals (owner_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_signals_tenant_id ON signals (tenant_id)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_signals_tenant_id")
    op.execute("DROP INDEX IF EXISTS ix_signals_owner_id")
    op.execute("ALTER TABLE signals DROP COLUMN IF EXISTS tenant_id")
    op.execute("ALTER TABLE signals DROP COLUMN IF EXISTS owner_id")
