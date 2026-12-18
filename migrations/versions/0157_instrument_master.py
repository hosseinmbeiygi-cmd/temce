"""Add the canonical BrsApi instrument identity registry.

This is additive and deliberately does not backfill guessed identifiers.  A
later provider-backed sync may populate missing fields and mark the row
complete only when the source supplies them.
"""

from __future__ import annotations

from alembic import op

revision = "0157"
down_revision = "0156"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS instrument_master (
            id VARCHAR(50) PRIMARY KEY,
            l18 VARCHAR(50) NOT NULL,
            l30 VARCHAR(200),
            l30_en VARCHAR(200),
            isin VARCHAR(50),
            code_12 VARCHAR(20),
            code_5 VARCHAR(20),
            code_4 VARCHAR(20),
            brsapi_id VARCHAR(50),
            market VARCHAR(50),
            m_board VARCHAR(120),
            m_board_id VARCHAR(20),
            m_board_code VARCHAR(20),
            cs VARCHAR(120),
            cs_id VARCHAR(20),
            cs_sub VARCHAR(160),
            cs_sub_id VARCHAR(20),
            state VARCHAR(30),
            source VARCHAR(40) NOT NULL DEFAULT 'brsapi',
            source_updated_at TIMESTAMP,
            raw_payload_hash VARCHAR(64),
            completeness_status VARCHAR(20) NOT NULL DEFAULT 'partial',
            metadata_json JSON,
            created_at TIMESTAMP NOT NULL DEFAULT now(),
            updated_at TIMESTAMP NOT NULL DEFAULT now(),
            CONSTRAINT uq_instrument_master_l18_market UNIQUE (l18, market),
            CONSTRAINT uq_instrument_master_isin UNIQUE (isin),
            CONSTRAINT uq_instrument_master_brsapi_id UNIQUE (brsapi_id)
        )
        """
    )
    for statement in (
        "CREATE INDEX IF NOT EXISTS ix_instrument_master_l18 ON instrument_master (l18)",
        "CREATE INDEX IF NOT EXISTS ix_instrument_master_code_5 ON instrument_master (code_5)",
        "CREATE INDEX IF NOT EXISTS ix_instrument_master_code_4 ON instrument_master (code_4)",
        "CREATE INDEX IF NOT EXISTS ix_instrument_master_market ON instrument_master (market)",
        "CREATE INDEX IF NOT EXISTS ix_instrument_master_cs ON instrument_master (cs_id, cs_sub_id)",
    ):
        op.execute(statement)


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: instrument identity data is retained until "
        "an explicitly reviewed archival plan exists."
    )
