"""Multi-session support: one row per signed-in browser/device.

The old design stored a single ``users.refresh_token`` column — every new
login overwrote it, silently invalidating the previous browser's session and
logging that device out on its next refresh ("kicked out after logging in on
my phone"). This table keeps one row per session, holding only the SHA-256 of
its refresh token, so several sessions coexist: rotation updates the row,
logout revokes its own row, a password change revokes them all.

Revision ID: 0129
Revises: 0128
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0129"
down_revision = "0128"
branch_labels = None
depends_on = None


def _table_exists(conn: sa.Connection, name: str) -> bool:
    inspector = sa.inspect(conn)
    return name in inspector.get_table_names()


def upgrade() -> None:
    conn = op.get_bind()
    if not _table_exists(conn, "user_sessions"):
        op.create_table(
            "user_sessions",
            sa.Column("id", sa.String(40), primary_key=True),
            sa.Column("user_id", sa.String(50), nullable=False),
            # SHA-256 of the refresh token — raw tokens are never stored.
            sa.Column("token_hash", sa.String(64), nullable=False),
            # naive UTC datetimes, matching the users table convention
            sa.Column("created_at", sa.DateTime()),
            sa.Column("last_refreshed_at", sa.DateTime()),
            sa.Column("revoked_at", sa.DateTime()),
        )
    conn = op.get_bind()
    existing_indexes = {i["name"] for i in sa.inspect(conn).get_indexes("user_sessions")}
    if "ix_user_sessions_user_id" not in existing_indexes:
        op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    if "uq_user_sessions_token_hash" not in existing_indexes:
        op.create_index(
            "uq_user_sessions_token_hash", "user_sessions", ["token_hash"], unique=True
        )
    if "ix_user_sessions_revoked_at" not in existing_indexes:
        op.create_index("ix_user_sessions_revoked_at", "user_sessions", ["revoked_at"])


def downgrade() -> None:
    op.drop_table("user_sessions")
