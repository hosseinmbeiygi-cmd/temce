"""Add the symbol-relation store required by the assessment surfaces.

The migration is additive only.  It does not alter or remove any legacy
tables, views, or data.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0155"
down_revision = "0154"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "symbol_relations",
        sa.Column("id", sa.String(50), primary_key=True),
        sa.Column("symbol_a", sa.String(50), nullable=False),
        sa.Column("symbol_b", sa.String(50), nullable=False),
        sa.Column("relation_type", sa.String(50), nullable=False),
        sa.Column("strength", sa.Float()),
        sa.Column("label", sa.String(200)),
        sa.Column("metadata_json", sa.Text()),
        sa.Column("source", sa.String(100)),
        sa.Column("detected_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_symbol_relations_symbol_a", "symbol_relations", ["symbol_a"])
    op.create_index("ix_symbol_relations_symbol_b", "symbol_relations", ["symbol_b"])
    op.create_index("ix_symbol_relations_relation_type", "symbol_relations", ["relation_type"])


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: symbol relations may contain user/product data "
        "and require explicit operator review before destructive rollback."
    )
