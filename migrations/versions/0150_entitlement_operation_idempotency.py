"""Add durable idempotency records for entitlement mutations."""

from __future__ import annotations

from alembic import op

revision = "0150"
down_revision = "0149"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS entitlement_operations (
            id VARCHAR(50) PRIMARY KEY,
            tenant_id VARCHAR(50) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            operator_id VARCHAR(50) NOT NULL,
            target_user_id VARCHAR(50) NOT NULL,
            idempotency_key VARCHAR(160) NOT NULL,
            request_hash VARCHAR(64) NOT NULL,
            grant_ids TEXT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'pending',
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_entitlement_operations_tenant_operator_key
                UNIQUE (tenant_id, operator_id, idempotency_key)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_entitlement_operations_target_user_id
        ON entitlement_operations (target_user_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_entitlement_operations_status
        ON entitlement_operations (status)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_entitlement_operations_status")
    op.execute("DROP INDEX IF EXISTS ix_entitlement_operations_target_user_id")
    op.execute("DROP TABLE IF EXISTS entitlement_operations")
