"""Add an optional canonical instrument scope to Codal attachments.

The column is intentionally nullable.  Historical attachments include
non-security notices and cannot be assigned an instrument safely from a
symbol string alone.  A separate provider-backed reconciliation may populate
only rows whose parent announcement already has a trusted identity.
"""

from __future__ import annotations

from alembic import op

revision = "0161"
down_revision = "0160"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE brsapi_codal_attachments
        ADD COLUMN IF NOT EXISTS instrument_id VARCHAR(50)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_brsapi_codal_attachments_instrument_id
        ON brsapi_codal_attachments (instrument_id)
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: Codal attachment identity data is retained "
        "until an explicitly reviewed archival plan exists."
    )

