"""Allow operator-granted access to carry an optional usage quota."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0135"
down_revision = "0134"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("entitlement_grants", sa.Column("quota_limit", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("entitlement_grants", "quota_limit")
