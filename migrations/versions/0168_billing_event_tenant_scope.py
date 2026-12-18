"""Add an optional tenant scope to the provider-neutral billing inbox.

Existing billing rows cannot be safely assigned to a tenant without a verified
provider-to-tenant mapping.  The column is therefore nullable and is intended
to be populated only by a trusted webhook reconciliation path.  The billing
event idempotency key remains provider-scoped and is not widened by guesswork.
"""

from __future__ import annotations

from alembic import op

revision = "0168"
down_revision = "0167"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS billing_events "
        "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.billing_events') IS NOT NULL
               AND to_regclass('public.tenants') IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = 'fk_billing_events_tenant_id'
               )
            THEN
                ALTER TABLE billing_events
                    ADD CONSTRAINT fk_billing_events_tenant_id
                    FOREIGN KEY (tenant_id) REFERENCES tenants(id)
                    ON DELETE SET NULL;
            END IF;
        END $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_billing_events_tenant_id "
        "ON billing_events (tenant_id)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE IF EXISTS billing_events "
        "DROP CONSTRAINT IF EXISTS fk_billing_events_tenant_id"
    )
    op.execute("DROP INDEX IF EXISTS ix_billing_events_tenant_id")
    op.execute(
        "ALTER TABLE IF EXISTS billing_events DROP COLUMN IF EXISTS tenant_id"
    )
