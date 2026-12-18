"""Keep the Codal provider tracing number as a first-class field.

Revision ID: 0159
Revises: 0158
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0159"
down_revision = "0158"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns("brsapi_codal_announcements")}
    if "tracing_no" not in columns:
        op.add_column(
            "brsapi_codal_announcements",
            sa.Column("tracing_no", sa.String(length=50), nullable=True),
        )
        op.create_index(
            "ix_brsapi_codal_announcements_tracing_no",
            "brsapi_codal_announcements",
            ["tracing_no"],
        )


def downgrade() -> None:
    raise RuntimeError("0159 is additive-only; retain Codal tracing provenance")
