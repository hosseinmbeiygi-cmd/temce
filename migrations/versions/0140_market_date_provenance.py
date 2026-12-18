"""Keep Jalali display dates and Gregorian query dates side by side."""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0140"
down_revision = "0139"
branch_labels = None
depends_on = None

_TABLES = ("quotes", "trades")
_MARKER = json.dumps({"migration": revision, "added": True}, sort_keys=True)


def _has_column(bind: sa.Connection, table: str, column: str) -> bool:
    return bool(
        bind.execute(
            sa.text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        ).scalar()
    )


def _comment(bind: sa.Connection, table: str, column: str) -> str | None:
    return bind.execute(
        sa.text(
            "SELECT col_description(a.attrelid, a.attnum) "
            "FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass(:table) AND a.attname = :column"
        ),
        {"table": f"public.{table}", "column": column},
    ).scalar()


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        for column, ddl, index in (
            ("gregorian_date", "DATE", f"ix_{table}_gregorian_date"),
            ("shamsi_date", "VARCHAR(10)", f"ix_{table}_shamsi_date"),
        ):
            if not _has_column(bind, table, column):
                op.execute(sa.text(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {ddl}'))
                op.execute(
                    sa.text(
                        f"COMMENT ON COLUMN \"{table}\".\"{column}\" IS :comment"
                    ),
                    {"comment": _MARKER},
                )
            op.execute(
                sa.text(f'CREATE INDEX IF NOT EXISTS "{index}" ON "{table}" ("{column}")')
            )


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(_TABLES):
        for column, index in (
            ("shamsi_date", f"ix_{table}_shamsi_date"),
            ("gregorian_date", f"ix_{table}_gregorian_date"),
        ):
            if _comment(bind, table, column) == _MARKER:
                op.execute(sa.text(f'DROP INDEX IF EXISTS "{index}"'))
                op.execute(sa.text(f'ALTER TABLE "{table}" DROP COLUMN "{column}"'))
