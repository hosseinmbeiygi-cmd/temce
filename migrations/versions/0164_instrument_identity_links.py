"""Create auditable links from legacy instrument registries to the master."""

from __future__ import annotations

from alembic import op

revision = "0164"
down_revision = "0163"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS instrument_identity_links (
            id BIGSERIAL PRIMARY KEY,
            legacy_table VARCHAR(100) NOT NULL,
            legacy_key VARCHAR(100) NOT NULL,
            instrument_id VARCHAR(50) NOT NULL
                REFERENCES instrument_master(id),
            match_method VARCHAR(30) NOT NULL,
            evidence JSON,
            status VARCHAR(20) NOT NULL DEFAULT 'active',
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            updated_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_identity_link_legacy_key
                UNIQUE (legacy_table, legacy_key)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_identity_link_instrument_id "
        "ON instrument_identity_links (instrument_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_identity_link_status "
        "ON instrument_identity_links (status)"
    )


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: identity links are audit evidence and must "
        "be retained until an explicitly reviewed archival plan exists."
    )

