"""Add trusted tenant scope to approval proposals and their audit trail.

Existing rows remain tenant-less. No tenant is inferred from user_id because
legacy ownership may be ambiguous when a user belongs to multiple tenants.
"""

from __future__ import annotations

from alembic import op

revision = "0177_proposal_tenant_scope"
down_revision = "0176_watchlist_tenant_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE proposals ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50)")
    op.execute("ALTER TABLE proposal_audit ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_proposals_tenant_id ON proposals (tenant_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_proposals_tenant_user_status "
        "ON proposals (tenant_id, user_id, status)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_proposal_audit_tenant_id ON proposal_audit (tenant_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_proposal_audit_tenant_proposal "
        "ON proposal_audit (tenant_id, proposal_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_proposal_audit_tenant_proposal")
    op.execute("DROP INDEX IF EXISTS ix_proposal_audit_tenant_id")
    op.execute("DROP INDEX IF EXISTS ix_proposals_tenant_user_status")
    op.execute("DROP INDEX IF EXISTS ix_proposals_tenant_id")
    op.execute("ALTER TABLE proposal_audit DROP COLUMN IF EXISTS tenant_id")
    op.execute("ALTER TABLE proposals DROP COLUMN IF EXISTS tenant_id")
