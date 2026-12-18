"""Add optional subject scope to entitlement grants.

Existing tenant-wide grants remain valid with ``user_id IS NULL``. New grants
can target one active tenant member without changing or backfilling legacy
rows.
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0141"
down_revision = "0140"
branch_labels = None
depends_on = None

_MARKER = json.dumps({"migration": revision, "added": True}, sort_keys=True)


def _has_column(bind: sa.Connection) -> bool:
    return bool(
        bind.execute(
            sa.text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'entitlement_grants' "
                "AND column_name = 'user_id'"
            )
        ).scalar()
    )


def _comment(bind: sa.Connection) -> str | None:
    return bind.execute(
        sa.text(
            "SELECT col_description(a.attrelid, a.attnum) "
            "FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass('public.entitlement_grants') "
            "AND a.attname = 'user_id'"
        )
    ).scalar()


def _comment_statement(comment: str) -> sa.sql.elements.TextClause:
    """Build PostgreSQL COMMENT DDL with a literal, not an unsupported bind."""
    rendered = sa.literal(comment).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    )
    return sa.text('COMMENT ON COLUMN "entitlement_grants"."user_id" IS ' + str(rendered))


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind):
        op.execute(
            sa.text(
                'ALTER TABLE "entitlement_grants" ADD COLUMN "user_id" '
                'VARCHAR(50) NULL REFERENCES "users" ("id") ON DELETE CASCADE'
            )
        )
        op.execute(_comment_statement(_MARKER))
    op.execute(
        sa.text(
            'CREATE INDEX IF NOT EXISTS "ix_entitlement_grants_user_id" '
            'ON "entitlement_grants" ("user_id")'
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _comment(bind) == _MARKER:
        op.execute(sa.text('DROP INDEX IF EXISTS "ix_entitlement_grants_user_id"'))
        op.execute(sa.text('ALTER TABLE "entitlement_grants" DROP COLUMN "user_id"'))
