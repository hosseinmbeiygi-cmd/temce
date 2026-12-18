"""brsapi_symbol_snapshots.sector_id: VARCHAR(20) -> INTEGER.

Why
---
``0004b_core_baseline.py:764`` creates this column as ``VARCHAR(20)`` while the
ORM declares ``sector_id: Mapped[int | None] = mapped_column(Integer)``
(``brsapi/models/tsetmc.py:54``) and the operational database stores it as
``integer``. ``TsetmcParser.parse_all_symbols`` therefore hands asyncpg an
``int`` for a varchar column and every write fails with

    invalid input for query argument $6 ...: 12 (expected str, got int)

which is what blocks ``sync_all_symbols`` on a fresh install. This migration
aligns the fresh schema with the ORM and the operational database; it does not
change the writer, the parser or any other column.

Contract
--------
Only values that are already integers survive. NULL stays NULL. Anything else
(empty string, whitespace, a decimal, a value outside ``int4``) aborts the
migration before the column is touched, with the counts and examples: there is
no defensible way to invent a sector id. The column is already ``integer`` on
databases shaped like production, so the upgrade is a no-op there.

Downgrade safety
----------------
Because the upgrade is a no-op when the column is already ``integer``, the
downgrade cannot decide from the type alone whether *this* migration converted
the column. The upgrade therefore records a marker in the column comment (with
any previous comment inside it); without that marker the downgrade refuses
before changing anything instead of turning a production-shaped database back
into the fresh-install shape.
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0139"
down_revision = "0138"
branch_labels = None
depends_on = None

SCHEMA = "public"
TABLE = "brsapi_symbol_snapshots"
COLUMN = "sector_id"
MATVIEW = "mv_latest_brsapi_symbol_snapshot"
MATVIEW_FQN = f"{SCHEMA}.{MATVIEW}"

MIGRATION = revision
INTEGER_PATTERN = r"^[+-]?[0-9]+$"
INT4_MIN = -2147483648
INT4_MAX = 2147483647


def _q(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _bind():
    return op.get_bind()


def _column_type(bind) -> str:
    row = bind.execute(
        sa.text(
            "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass(:tbl) AND a.attname = :col "
            "AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"tbl": f"{SCHEMA}.{TABLE}", "col": COLUMN},
    ).scalar()
    if row is None:
        raise RuntimeError(f"{SCHEMA}.{TABLE}.{COLUMN} does not exist")
    return str(row)


def _column_default(bind) -> str | None:
    value = bind.execute(
        sa.text(
            "SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d "
            "JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum "
            "WHERE d.adrelid = to_regclass(:tbl) AND a.attname = :col"
        ),
        {"tbl": f"{SCHEMA}.{TABLE}", "col": COLUMN},
    ).scalar()
    return None if value is None else str(value)


def _column_comment(bind) -> str | None:
    value = bind.execute(
        sa.text(
            "SELECT col_description(a.attrelid, a.attnum) FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass(:tbl) AND a.attname = :col "
            "AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"tbl": f"{SCHEMA}.{TABLE}", "col": COLUMN},
    ).scalar()
    return None if value is None else str(value)


def _set_column_comment(bind, value: str | None) -> None:
    target = f"{SCHEMA}.{_q(TABLE)}.{_q(COLUMN)}"
    if value is None:
        bind.execute(sa.text(f"COMMENT ON COLUMN {target} IS NULL"))
    else:
        bind.execute(sa.text(f"COMMENT ON COLUMN {target} IS {_sql_literal(value)}"))


def _read_marker(bind) -> tuple[bool, str | None]:
    raw = _column_comment(bind)
    if not raw:
        return False, None
    try:
        payload = json.loads(raw)
    except ValueError:
        return False, None
    if not isinstance(payload, dict) or payload.get("migration") != MIGRATION:
        return False, None
    prior = payload.get("prior_comment")
    return bool(payload.get("converted")), (prior if isinstance(prior, str) else None)


def _write_marker(bind, prior: str | None) -> None:
    _set_column_comment(bind, json.dumps(
        {"migration": MIGRATION, "converted": True, "prior_comment": prior},
        ensure_ascii=False, sort_keys=True,
    ))


def _dependents(bind) -> list[tuple[str, str]]:
    """Objects whose rewrite rule reads the converted column (name, relkind)."""
    rows = bind.execute(
        sa.text(
            "SELECT DISTINCT c.relname, c.relkind::text AS kind "
            "FROM pg_depend d "
            "JOIN pg_rewrite r ON r.oid = d.objid "
            "JOIN pg_class c ON c.oid = r.ev_class "
            "JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid "
            "WHERE d.refclassid = 'pg_class'::regclass "
            "  AND d.refobjid = to_regclass(:tbl) "
            "  AND a.attname = :col "
            "  AND c.oid <> d.refobjid "
            "ORDER BY c.relname"
        ),
        {"tbl": f"{SCHEMA}.{TABLE}", "col": COLUMN},
    ).all()
    return [(str(r[0]), str(r[1])) for r in rows]


def _deps_of(bind, name: str) -> list[str]:
    rows = bind.execute(
        sa.text(
            "SELECT DISTINCT c.relname FROM pg_depend d "
            "JOIN pg_rewrite r ON r.oid = d.objid "
            "JOIN pg_class c ON c.oid = r.ev_class "
            "WHERE d.refclassid = 'pg_class'::regclass "
            "  AND d.refobjid = to_regclass(:ref) AND c.oid <> d.refobjid ORDER BY 1"
        ),
        {"ref": f"{SCHEMA}.{name}"},
    ).scalars().all()
    return [str(r) for r in rows]


def _grants(bind, name: str) -> list[tuple[str, str]]:
    rows = bind.execute(
        sa.text(
            "SELECT CASE WHEN g.grantee = 0 THEN 'PUBLIC' "
            "            ELSE pg_get_userbyid(g.grantee) END, g.privilege_type "
            "FROM pg_class c, aclexplode(c.relacl) AS g WHERE c.oid = to_regclass(:ref)"
        ),
        {"ref": f"{SCHEMA}.{name}"},
    ).all()
    return [(str(r[0]), str(r[1])) for r in rows]


def _apply_grants(bind, name: str, grants: list[tuple[str, str]]) -> None:
    for role, privilege in grants:
        target = "PUBLIC" if role == "PUBLIC" else _q(role)
        bind.execute(sa.text(f"GRANT {privilege} ON {SCHEMA}.{_q(name)} TO {target}"))


def _comment(bind, name: str):
    return bind.execute(
        sa.text("SELECT obj_description(to_regclass(:ref), 'pg_class')"),
        {"ref": f"{SCHEMA}.{name}"},
    ).scalar()


def _indexdefs(bind, name: str) -> list[str]:
    rows = bind.execute(
        sa.text(
            "SELECT indexdef FROM pg_indexes "
            "WHERE schemaname = :sch AND tablename = :tbl ORDER BY indexname"
        ),
        {"sch": SCHEMA, "tbl": name},
    ).scalars().all()
    return [str(r) for r in rows]


def _is_populated(bind, name: str) -> bool:
    return bool(bind.execute(
        sa.text("SELECT relispopulated FROM pg_class WHERE oid = to_regclass(:ref)"),
        {"ref": f"{SCHEMA}.{name}"},
    ).scalar())


def _validate(bind) -> dict[str, int]:
    """Count rows that cannot become an ``integer`` without inventing a value."""
    value = f"btrim({_q(COLUMN)}::text)"
    row = bind.execute(
        sa.text(
            "SELECT count(*) AS total, "
            f"count(*) FILTER (WHERE {_q(COLUMN)} IS NULL) AS nulls, "
            f"count(*) FILTER (WHERE {_q(COLUMN)} IS NOT NULL AND {value} = '') AS blanks, "
            f"count(*) FILTER (WHERE {_q(COLUMN)} IS NOT NULL AND {value} <> '' "
            f"                 AND {value} !~ :pat) AS non_integer, "
            f"count(*) FILTER (WHERE {_q(COLUMN)} IS NOT NULL AND {value} ~ :pat "
            f"                 AND ({value}::numeric < {INT4_MIN} "
            f"                      OR {value}::numeric > {INT4_MAX})) AS out_of_range "
            f"FROM {SCHEMA}.{_q(TABLE)}"
        ),
        {"pat": INTEGER_PATTERN},
    ).one()
    stats = {
        "total": int(row.total),
        "nulls": int(row.nulls),
        "blanks": int(row.blanks),
        "non_integer": int(row.non_integer),
        "out_of_range": int(row.out_of_range),
    }

    bad = stats["blanks"] + stats["non_integer"] + stats["out_of_range"]
    if bad:
        examples = bind.execute(
            sa.text(
                f"SELECT DISTINCT {_q(COLUMN)}::text FROM {SCHEMA}.{_q(TABLE)} "
                f"WHERE {_q(COLUMN)} IS NOT NULL AND ({value} = '' OR {value} !~ :pat "
                f"     OR ({value} ~ :pat AND ({value}::numeric < {INT4_MIN} "
                f"         OR {value}::numeric > {INT4_MAX}))) "
                "ORDER BY 1 LIMIT 3"
            ),
            {"pat": INTEGER_PATTERN},
        ).scalars().all()
        raise RuntimeError(
            "0139 aborted before changing the column type: "
            f"{TABLE}.{COLUMN} holds {stats['blanks']} empty value(s), "
            f"{stats['non_integer']} non-integer value(s) and "
            f"{stats['out_of_range']} value(s) outside int4 "
            f"(examples: {list(examples)}). "
            "A sector id cannot be invented: clean or decide these rows first."
        )

    # Force the real cast in a savepoint so an unexpected value aborts with this
    # message instead of a raw DataError halfway through the table rewrite.
    nested = bind.begin_nested()
    try:
        bind.execute(sa.text(
            f"SELECT count(*) FROM {SCHEMA}.{_q(TABLE)} "
            f"WHERE {_q(COLUMN)} IS NOT NULL AND {value} <> '' "
            f"AND ({value}::integer) IS NULL"
        )).scalar()
    except Exception as exc:  # noqa: BLE001
        nested.rollback()
        raise RuntimeError(
            "0139 aborted: at least one value in "
            f"{TABLE}.{COLUMN} looks numeric but cannot become an integer "
            f"({type(exc).__name__}: {str(exc).splitlines()[0]})."
        ) from exc
    else:
        nested.commit()

    return stats


def _capture(bind) -> dict:
    """Snapshot every dependent so it can be rebuilt verbatim after the ALTER."""
    views: list[dict] = []
    matview = None
    for name, kind in _dependents(bind):
        if kind == "m":
            if name != MATVIEW:
                raise RuntimeError(
                    f"0139: unexpected materialized view {name!r} reads {COLUMN}; "
                    "this migration only knows how to rebuild the pinned one."
                )
            matview = {
                "name": name,
                "definition": bind.execute(
                    sa.text("SELECT pg_get_viewdef(to_regclass(:ref), true)"),
                    {"ref": MATVIEW_FQN},
                ).scalar(),
                "indexes": _indexdefs(bind, name),
                "grants": _grants(bind, name),
                "comment": _comment(bind, name),
                "populated": _is_populated(bind, name),
            }
        elif kind == "v":
            downstream = _deps_of(bind, name)
            if downstream:
                raise RuntimeError(
                    f"0139: view {name!r} reads {COLUMN} and has its own dependents "
                    f"{downstream}; the drop/recreate order is not implemented. "
                    "Handle it manually."
                )
            views.append({
                "name": name,
                "definition": bind.execute(
                    sa.text("SELECT pg_get_viewdef(to_regclass(:ref), true)"),
                    {"ref": f"{SCHEMA}.{name}"},
                ).scalar(),
                "grants": _grants(bind, name),
                "comment": _comment(bind, name),
            })
        else:
            raise RuntimeError(
                f"0139: object {name!r} (relkind={kind}) reads {COLUMN}; not handled."
            )
    return {"views": views, "matview": matview}


def _drop_dependents(bind, snapshot: dict) -> None:
    for view in snapshot["views"]:
        bind.execute(sa.text(f"DROP VIEW IF EXISTS {SCHEMA}.{_q(view['name'])}"))
    if snapshot["matview"] is not None:
        bind.execute(sa.text(f"DROP MATERIALIZED VIEW IF EXISTS {MATVIEW_FQN}"))


def _recreate_views(bind, snapshot: dict) -> None:
    for view in snapshot["views"]:
        bind.execute(sa.text(
            f"CREATE VIEW {SCHEMA}.{_q(view['name'])} AS {view['definition']}"
        ))
        _apply_grants(bind, view["name"], view["grants"])
        if view["comment"]:
            bind.execute(sa.text(
                f"COMMENT ON VIEW {SCHEMA}.{_q(view['name'])} "
                f"IS {_sql_literal(view['comment'])}"
            ))


def _recreate_matview(bind, snapshot: dict | None) -> None:
    if snapshot is None:
        return
    bind.execute(sa.text(
        f"CREATE MATERIALIZED VIEW {MATVIEW_FQN} AS {snapshot['definition']}"
    ))
    for ddl in snapshot["indexes"]:
        bind.execute(sa.text(ddl))
    _apply_grants(bind, MATVIEW, snapshot["grants"])
    if snapshot["comment"]:
        bind.execute(sa.text(
            f"COMMENT ON MATERIALIZED VIEW {MATVIEW_FQN} "
            f"IS {_sql_literal(snapshot['comment'])}"
        ))
    if snapshot["populated"]:
        # A rebuilt matview starts empty; refresh inside this transaction so no
        # reader ever sees an unpopulated view.
        bind.execute(sa.text(f"REFRESH MATERIALIZED VIEW {MATVIEW_FQN}"))


def upgrade() -> None:
    bind = _bind()
    current = _column_type(bind)
    print(f"[0139] {TABLE}.{COLUMN} is {current}")

    if current == "integer":
        print("[0139] already integer — no type change, no view rebuild")
        return
    if current not in {"character varying(20)", "character varying", "text"}:
        raise RuntimeError(
            f"[0139] refusing to convert {TABLE}.{COLUMN} from unexpected type {current}"
        )
    default = _column_default(bind)
    if default is not None:
        raise RuntimeError(
            f"[0139] {TABLE}.{COLUMN} has DEFAULT {default}; converting it would need a "
            "decision this migration must not make. Drop or decide the default first."
        )

    stats = _validate(bind)
    print(
        f"[0139] rows={stats['total']} nulls={stats['nulls']} blanks={stats['blanks']} "
        f"non_integer={stats['non_integer']} out_of_range={stats['out_of_range']}"
    )

    snapshot = _capture(bind)
    print(
        "[0139] dependents: matview="
        f"{MATVIEW if snapshot['matview'] else None} "
        f"views={[v['name'] for v in snapshot['views']]}"
    )
    prior_comment = _column_comment(bind)
    _drop_dependents(bind, snapshot)

    bind.execute(sa.text(
        f"ALTER TABLE {SCHEMA}.{_q(TABLE)} "
        f"ALTER COLUMN {_q(COLUMN)} TYPE integer "
        f"USING (btrim({_q(COLUMN)}::text)::integer)"
    ))
    _write_marker(bind, prior_comment)

    _recreate_views(bind, snapshot)
    _recreate_matview(bind, snapshot["matview"])
    print("[0139] done: integer, dependents rebuilt from their captured definitions")


def downgrade() -> None:
    bind = _bind()
    current = _column_type(bind)
    if current != "integer":
        print(f"[0139] downgrade skipped: column is {current}, not integer")
        return

    converted, prior_comment = _read_marker(bind)
    if not converted:
        raise RuntimeError(
            "0139 downgrade stopped before changing anything: this instance was not "
            f"converted by 0139 (no marker on {TABLE}.{COLUMN}), so the column is already "
            "in its pre-0139 shape. The migration refuses to guess from the column type "
            "and refuses to rebuild the views into the fresh-install shape. If you really "
            "need alembic_version at 0138 on this instance, decide that deliberately - "
            "the schema needs no work."
        )

    snapshot = _capture(bind)
    _drop_dependents(bind, snapshot)

    bind.execute(sa.text(
        f"ALTER TABLE {SCHEMA}.{_q(TABLE)} "
        f"ALTER COLUMN {_q(COLUMN)} TYPE varchar(20) "
        f"USING ({_q(COLUMN)}::text)"
    ))
    _set_column_comment(bind, prior_comment)

    _recreate_views(bind, snapshot)
    _recreate_matview(bind, snapshot["matview"])
    print("[0139] downgraded: varchar(20), dependents rebuilt")
