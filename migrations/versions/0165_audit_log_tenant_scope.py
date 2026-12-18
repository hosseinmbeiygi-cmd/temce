"""Add an indexed tenant scope to audit logs without rewriting legacy rows."""

from __future__ import annotations

from alembic import op

revision = "0165"
down_revision = "0164"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy audit rows remain valid with NULL tenant_id. New tenant-aware
    # writes populate it explicitly; no historical tenant is inferred.
    op.execute(
        "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_audit_logs_tenant_id "
        "ON audit_logs (tenant_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_audit_logs_tenant_id")
    op.execute("ALTER TABLE audit_logs DROP COLUMN IF EXISTS tenant_id")
