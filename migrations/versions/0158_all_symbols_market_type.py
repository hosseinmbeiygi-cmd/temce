"""Persist the AllSymbols market group on realtime snapshots.

Revision ID: 0158
Revises: 0157
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0158"
down_revision = "0157"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {c["name"] for c in inspector.get_columns("brsapi_symbol_snapshots")}
    if "all_symbols_type" not in columns:
        op.add_column(
            "brsapi_symbol_snapshots",
            sa.Column(
                "all_symbols_type",
                sa.String(length=1),
                nullable=False,
                server_default="1",
                comment="BrsApi AllSymbols type: 1..5 market/instrument group",
            ),
        )


def downgrade() -> None:
    raise RuntimeError("0158 is additive-only; do not drop market provenance from snapshots")
