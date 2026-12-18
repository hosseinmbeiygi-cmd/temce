"""brsapi_symbol_snapshots.fetched_at: VARCHAR(30) -> TIMESTAMPTZ.

Revision ID: 0133
Revises: 0132

Why
---
`alembic upgrade head` on an empty database creates this column as
``VARCHAR(30)`` (``0004b_core_baseline.py``), while the operational database has
``timestamptz DEFAULT now()``. ``services/alert_engine/data.py`` binds a real
``datetime`` for ``fetched_at >= :cut``; against a varchar column PostgreSQL
infers ``text`` for the parameter and asyncpg rejects it
("expected str, got datetime"). ``_rows()`` swallows the error, ``load_market``
loses market breadth and every ``new_entry`` decision is blocked by
``market_breadth: missing``. This migration removes that failure.

Timezone policy (proven from the producers, not assumed)
---------------------------------------------------------
Every producer of this column writes a **naive UTC wall clock**:

* ``brsapi/parsers/tsetmc.py:104`` — ``datetime.now(UTC).replace(microsecond=0,
  tzinfo=None)``; the record is written as a ``datetime`` (``:143``).
* ``brsapi/services/sync_service.py:577,582`` — ``_naive_utc(received_at)`` and the
  parser's type is preserved, so a naive UTC ``datetime`` reaches asyncpg.
* ``core/time/__init__.py:32-39`` — ``utc_now_naive()`` is
  ``now_utc().replace(tzinfo=None)``.
* Legacy string writers use ``datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S')``
  (``brsapi/parsers/tsetmc.py:28,348,377``) — no offset, UTC wall clock.

Therefore the conversion is ``btrim(value)::timestamp AT TIME ZONE 'UTC'``,
explicit and independent of the session ``TimeZone``.

Fail-closed policy
------------------
Values that are empty, outside the naive-timestamp shape, or carry an explicit
offset cannot be converted without guessing. This migration counts them first
and aborts with a readable message (no silent NULLs, no "assume local time",
no mixed conventions). NULL stays NULL: it is not evidence of another
convention and introduces no invented instant.

Dependent objects
-----------------
Two objects read this column and block ``ALTER COLUMN ... TYPE``:

* ``mv_latest_brsapi_symbol_snapshot`` (materialized view, revision 0048) — it
  was built with ``SELECT *``, which froze its column set before ``0121`` added
  ``instrument_id``. It is captured (definition source = explicit list, indexes,
  ACL, comment, populated flag), dropped, and rebuilt with an **explicit column
  list** in the operational order, which also removes the permanent
  "fresh install misses instrument_id" divergence.
* ``vw_fund_symbols`` (plain view, revision 0104) — exposes ``fetched_at`` as an
  output column. Its stored definition is captured with
  ``pg_get_viewdef(..., true)``, it is dropped and recreated verbatim, so its
  output column follows the new type without inventing a cast.

Anything else that reads the column, or a view with its own dependents (which
would need a drop/recreate ordering this migration does not attempt), aborts
the migration and is named in the error.

If the column is already ``timestamptz`` the migration does nothing at all: no
type change, no view rebuild, no rewrite.

Downgrade safety
----------------
Because the upgrade is a no-op on an already-``timestamptz`` instance, the
downgrade cannot decide from the column type alone whether *this* migration
performed a conversion. Guessing would turn a production-shaped database back
into the fresh-install shape with one command. So the upgrade records a durable
marker (a JSON comment on the column, carrying any previous comment):

* marker present -> downgrade reverts the type and rebuilds the views;
* marker absent  -> downgrade changes nothing and stops with a clear message.

The downgrade keeps microsecond precision: ``varchar(30)`` holds the 26-character
form ``YYYY-MM-DD HH24:MI:SS.US``, so fractions are not truncated by the column
width. Whole-second values are written back in the 19-character form the
producers emit.

A downgrade is a deliberate act, not a rollback reflex: it restores a ``varchar``
column that the current writers (which hand over ``datetime`` objects) cannot
insert into at all, so application writes stop until the schema goes forward
again. The marker lives in the column comment, so it survives restarts; a manual
``COMMENT ON COLUMN`` overwrite discards it, after which the downgrade refuses.
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision = "0133"
down_revision = "0132"
branch_labels = None
depends_on = None

SCHEMA = "public"
TABLE = "brsapi_symbol_snapshots"
COLUMN = "fetched_at"
MATVIEW = "mv_latest_brsapi_symbol_snapshot"
MATVIEW_FQN = f"{SCHEMA}.{MATVIEW}"

# Contract of the column, as produced by every writer listed above: a naive
# timestamp with an optional fractional part, no offset, no timezone name.
NAIVE_TS_PATTERN = r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d{1,6})?$"

# Durable marker written by upgrade so downgrade never guesses from the type.
MARKER_MIGRATION = revision
MARKER_CONVERTED = True

# The matview column list, in the operational order recorded from
# pg_get_viewdef on the operational database (audit/alerts-detail/schema/live.txt).
MV_COLUMNS = (
    "id", "ins_id", "symbol", "name", "isin", "sector", "sector_id",
    "shares_count", "base_volume", "market_value", "eps", "pe_ratio",
    "price_min", "price_max", "price_yesterday", "price_first", "price_last",
    "price_last_change", "price_last_change_pct", "price_close",
    "price_close_change", "price_close_change_pct", "trade_count",
    "trade_volume", "trade_value", "buy_real_count", "buy_legal_count",
    "sell_real_count", "sell_legal_count", "buy_real_volume",
    "buy_legal_volume", "sell_real_volume", "sell_legal_volume",
    "bid_count_1", "bid_volume_1", "bid_price_1",
    "bid_count_2", "bid_volume_2", "bid_price_2",
    "bid_count_3", "bid_volume_3", "bid_price_3",
    "bid_count_4", "bid_volume_4", "bid_price_4",
    "bid_count_5", "bid_volume_5", "bid_price_5",
    "ask_count_1", "ask_volume_1", "ask_price_1",
    "ask_count_2", "ask_volume_2", "ask_price_2",
    "ask_count_3", "ask_volume_3", "ask_price_3",
    "ask_count_4", "ask_volume_4", "ask_price_4",
    "ask_count_5", "ask_volume_5", "ask_price_5",
    "time", "fetched_at", "raw_json", "created_at",
    "instrument_id", "updated_at", "gregorian_date", "shamsi_date",
)

MATVIEW_INDEXES = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_mv_latest_brsapi_symbol_snapshot_symbol "
    "ON {mv} (symbol)",
    "CREATE INDEX IF NOT EXISTS ix_mv_latest_brsapi_snapshot_isin ON {mv} (isin)",
)


def _q(name: str) -> str:
    """Quote one identifier."""
    return '"' + name.replace('"', '""') + '"'


def _sql_literal(value: str) -> str:
    """Quote one string literal (COMMENT is utility syntax and takes no bind parameters)."""
    return "'" + str(value).replace("'", "''") + "'"


def _bind():
    return op.get_bind()


def _column_type(bind) -> str:
    row = bind.execute(
        sa.text(
            "SELECT format_type(a.atttypid, a.atttypmod) "
            "FROM pg_attribute a "
            "WHERE a.attrelid = to_regclass(:tbl) AND a.attname = :col "
            "AND a.attnum > 0 AND NOT a.attisdropped"
        ),
        {"tbl": f"{SCHEMA}.{TABLE}", "col": COLUMN},
    ).scalar()
    if row is None:
        raise RuntimeError(f"{SCHEMA}.{TABLE}.{COLUMN} does not exist")
    return str(row)


def _has_column(bind, name: str) -> bool:
    return bool(
        bind.execute(
            sa.text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = :sch AND table_name = :tbl AND column_name = :col"
            ),
            {"sch": SCHEMA, "tbl": TABLE, "col": name},
        ).scalar()
    )


def _dependents(bind) -> list[tuple[str, str]]:
    """Objects whose rewrite rule reads the converted column (name, relkind)."""
    rows = bind.execute(
        sa.text(
            "SELECT DISTINCT c.relname, c.relkind::text AS kind "
            "FROM pg_depend d "
            "JOIN pg_rewrite r ON r.oid = d.objid "
            "JOIN pg_class c ON c.oid = r.ev_class "
            "JOIN pg_attribute a "
            "  ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid "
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
            "SELECT DISTINCT c.relname "
            "FROM pg_depend d "
            "JOIN pg_rewrite r ON r.oid = d.objid "
            "JOIN pg_class c ON c.oid = r.ev_class "
            "WHERE d.refclassid = 'pg_class'::regclass "
            "  AND d.refobjid = to_regclass(:ref) AND c.oid <> d.refobjid "
            "ORDER BY 1"
        ),
        {"ref": f"{SCHEMA}.{name}"},
    ).scalars().all()
    return [str(r) for r in rows]


def _grants(bind, name: str) -> list[tuple[str, str]]:
    rows = bind.execute(
        sa.text(
            "SELECT CASE WHEN g.grantee = 0 THEN 'PUBLIC' "
            "            ELSE pg_get_userbyid(g.grantee) END, g.privilege_type "
            "FROM pg_class c, aclexplode(c.relacl) AS g "
            "WHERE c.oid = to_regclass(:ref)"
        ),
        {"ref": f"{SCHEMA}.{name}"},
    ).all()
    return [(str(r[0]), str(r[1])) for r in rows]


def _comment(bind, name: str):
    return bind.execute(
        sa.text("SELECT obj_description(to_regclass(:ref), 'pg_class')"),
        {"ref": f"{SCHEMA}.{name}"},
    ).scalar()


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
    """Was this column converted by this revision? Returns (converted, prior comment)."""
    raw = _column_comment(bind)
    if not raw:
        return False, None
    try:
        payload = json.loads(raw)
    except ValueError:
        return False, None
    if not isinstance(payload, dict) or payload.get("migration") != MARKER_MIGRATION:
        return False, None
    prior = payload.get("prior_comment")
    return bool(payload.get("converted")) is MARKER_CONVERTED, (
        prior if isinstance(prior, str) else None
    )


def _write_marker(bind, prior: str | None) -> None:
    payload = {
        "migration": MARKER_MIGRATION,
        "converted": MARKER_CONVERTED,
        "prior_comment": prior,
    }
    _set_column_comment(bind, json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _relkind(bind, name: str):
    return bind.execute(
        sa.text("SELECT relkind::text FROM pg_class WHERE oid = to_regclass(:ref)"),
        {"ref": f"{SCHEMA}.{name}"},
    ).scalar()


def _apply_grants(bind, name: str, grants: list[tuple[str, str]]) -> None:
    for role, privilege in grants:
        target = "PUBLIC" if role == "PUBLIC" else _q(role)
        bind.execute(sa.text(
            f"GRANT {privilege} ON {SCHEMA}.{_q(name)} TO {target}"
        ))


def _validate_values(bind) -> dict[str, int]:
    """Count rows that cannot be converted under the dated, offset-free contract."""
    row = bind.execute(
        sa.text(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE fetched_at IS NULL) AS nulls, "
            "count(*) FILTER (WHERE fetched_at IS NOT NULL "
            "                 AND btrim(fetched_at::text) = '') AS blanks, "
            "count(*) FILTER (WHERE fetched_at IS NOT NULL "
            "                 AND btrim(fetched_at::text) <> '' "
            "                 AND btrim(fetched_at::text) !~ :pattern) AS off_contract "
            f"FROM {SCHEMA}.{_q(TABLE)}"
        ),
        {"pattern": NAIVE_TS_PATTERN},
    ).one()
    stats = {"total": int(row.total), "nulls": int(row.nulls),
             "blanks": int(row.blanks), "off_contract": int(row.off_contract)}

    if stats["blanks"] or stats["off_contract"]:
        examples = bind.execute(
            sa.text(
                "SELECT DISTINCT fetched_at::text FROM "
                f"{SCHEMA}.{_q(TABLE)} "
                "WHERE fetched_at IS NOT NULL AND btrim(fetched_at::text) <> '' "
                "AND btrim(fetched_at::text) !~ :pattern "
                "ORDER BY 1 LIMIT 3"
            ),
            {"pattern": NAIVE_TS_PATTERN},
        ).scalars().all()
        raise RuntimeError(
            "0133 aborted before changing the column type: "
            f"{TABLE}.{COLUMN} holds {stats['blanks']} empty value(s) and "
            f"{stats['off_contract']} value(s) outside the naive-timestamp contract "
            f"(examples: {list(examples)}). "
            "No conversion policy exists for these rows: an offset or a local-time "
            "value would make the instant ambiguous. Clean or decide them first."
        )

    # The shape can look right while the date cannot exist (e.g. 2026-02-31).
    # Force the real cast inside a savepoint so a bad row aborts with our message
    # instead of a raw DataError halfway through the table rewrite.
    nested = bind.begin_nested()
    try:
        bind.execute(
            sa.text(
                f"SELECT count(*) FROM {SCHEMA}.{_q(TABLE)} "
                "WHERE fetched_at IS NOT NULL AND btrim(fetched_at::text) <> '' "
                "AND (btrim(fetched_at::text)::timestamp AT TIME ZONE 'UTC') IS NULL"
            )
        ).scalar()
    except Exception as exc:  # noqa: BLE001
        nested.rollback()
        raise RuntimeError(
            "0133 aborted: at least one value in "
            f"{TABLE}.{COLUMN} matches the shape but is not a valid timestamp "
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
                    f"0133: unexpected materialized view {name!r} reads {COLUMN}; "
                    "this migration only knows how to rebuild the pinned one."
                )
            matview = {
                "name": name,
                "grants": _grants(bind, name),
                "comment": _comment(bind, name),
            }
        elif kind == "v":
            downstream = _deps_of(bind, name)
            if downstream:
                raise RuntimeError(
                    f"0133: view {name!r} reads {COLUMN} and has its own dependents "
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
                f"0133: object {name!r} (relkind={kind}) reads {COLUMN}; not handled."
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


def _recreate_matview(bind, snapshot: dict | None, columns: tuple[str, ...]) -> None:
    if snapshot is None:
        return
    missing = [c for c in columns if not _has_column(bind, c)]
    if missing:
        raise RuntimeError(
            f"cannot rebuild {MATVIEW_FQN}: {TABLE} is missing column(s) {missing}"
        )
    select_list = ", ".join(_q(c) for c in columns)
    bind.execute(sa.text(
        f"CREATE MATERIALIZED VIEW {MATVIEW_FQN} AS "
        f"SELECT DISTINCT ON (symbol) {select_list} "
        f"FROM {SCHEMA}.{_q(TABLE)} ORDER BY symbol, id DESC"
    ))
    for ddl in MATVIEW_INDEXES:
        bind.execute(sa.text(ddl.format(mv=MATVIEW_FQN)))
    _apply_grants(bind, MATVIEW, snapshot["grants"])
    if snapshot["comment"]:
        bind.execute(sa.text(
            f"COMMENT ON MATERIALIZED VIEW {MATVIEW_FQN} IS {_sql_literal(snapshot['comment'])}"
        ))
    # A rebuilt matview starts empty; the original was populated. Refresh inside
    # this transaction so no reader ever sees an unpopulated view.
    bind.execute(sa.text(f"REFRESH MATERIALIZED VIEW {MATVIEW_FQN}"))


def upgrade() -> None:
    bind = _bind()
    current = _column_type(bind)
    print(f"[0133] {TABLE}.{COLUMN} is {current}")

    if current == "timestamp with time zone":
        print("[0133] already timestamptz — no type change, no view rebuild")
        return
    if current not in {"character varying(30)", "character varying", "text"}:
        raise RuntimeError(
            f"[0133] refusing to convert {TABLE}.{COLUMN} from unexpected type {current}"
        )

    stats = _validate_values(bind)
    print(
        f"[0133] rows={stats['total']} nulls={stats['nulls']} "
        f"blanks={stats['blanks']} off_contract={stats['off_contract']} "
        "(contract: naive UTC wall clock, no offset)"
    )

    snapshot = _capture(bind)
    print(
        "[0133] dependents: matview="
        f"{MATVIEW if snapshot['matview'] else None} views={[v['name'] for v in snapshot['views']]}"
    )
    prior_comment = _column_comment(bind)
    _drop_dependents(bind, snapshot)

    bind.execute(sa.text(
        f"ALTER TABLE {SCHEMA}.{_q(TABLE)} "
        f"ALTER COLUMN {_q(COLUMN)} TYPE timestamp with time zone "
        f"USING (btrim({_q(COLUMN)}::text)::timestamp AT TIME ZONE 'UTC')"
    ))
    bind.execute(sa.text(
        f"ALTER TABLE {SCHEMA}.{_q(TABLE)} "
        f"ALTER COLUMN {_q(COLUMN)} SET DEFAULT now()"
    ))
    _write_marker(bind, prior_comment)

    _recreate_views(bind, snapshot)
    _recreate_matview(bind, snapshot["matview"], MV_COLUMNS)
    print("[0133] done: timestamptz, dependents rebuilt (matview with an explicit column list)")


def downgrade() -> None:
    bind = _bind()
    current = _column_type(bind)
    if current != "timestamp with time zone":
        print(f"[0133] downgrade skipped: column is {current}, not timestamptz")
        return

    converted, prior_comment = _read_marker(bind)
    if not converted:
        raise RuntimeError(
            "0133 downgrade stopped before changing anything: this instance was not "
            f"converted by 0133 (no marker on {TABLE}.{COLUMN}), so the column is already "
            "in its 0132 shape. The migration refuses to guess from the column type and "
            "refuses to rebuild the views into the fresh-install shape. If you really need "
            "alembic_version at 0132 on this instance, decide that deliberately - the schema "
            "needs no work."
        )

    snapshot = _capture(bind)
    _drop_dependents(bind, snapshot)

    # varchar(30) fits the 26-character form with microseconds, so the frame is
    # kept; whole-second values keep the 19-character form the producers emit.
    bind.execute(sa.text(
        f"ALTER TABLE {SCHEMA}.{_q(TABLE)} "
        f"ALTER COLUMN {_q(COLUMN)} TYPE varchar(30) "
        "USING (CASE WHEN (extract(microsecond FROM "
        f"{_q(COLUMN)})::bigint % 1000000) = 0 "
        f"THEN to_char({_q(COLUMN)} AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') "
        f"ELSE to_char({_q(COLUMN)} AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS.US') END)"
    ))
    bind.execute(sa.text(
        f"ALTER TABLE {SCHEMA}.{_q(TABLE)} ALTER COLUMN {_q(COLUMN)} DROP DEFAULT"
    ))
    _set_column_comment(bind, prior_comment)

    _recreate_views(bind, snapshot)
    # The pre-0133 view never carried instrument_id; same column set minus it.
    _recreate_matview(
        bind, snapshot["matview"], tuple(c for c in MV_COLUMNS if c != "instrument_id")
    )
    print("[0133] downgraded: varchar(30) in UTC wall-clock form, dependents rebuilt")
