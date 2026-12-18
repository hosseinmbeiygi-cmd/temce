from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, cast, column, func, literal, or_, select, table, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.database import get_session
from core.logging import get_logger
from schemas.common.responses import ApiResponse

logger = get_logger(__name__)

router = APIRouter()

# Table names are interpolated into SQL as identifiers (quoted). Only accept
# plain snake_case names — anything else is rejected before reaching a query.
_SAFE_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")

TABLE_ORDER = [
    "instruments", "quotes", "trades", "signals", "recommendations",
    "indicators", "news_articles", "codal_reports", "markets",
    "macro_indicators", "alerts", "alert_history", "orderbooks",
    "backtest_runs", "backtest_trades", "portfolios", "portfolio_positions",
    "ml_models", "ml_model_versions", "ml_training_runs",
    "users", "job_runs", "audit_logs", "provider_health", "provider_health_history",
]

# Even administrators do not need credential material in a table-browser
# response. Keep this deny-list centralized so a newly exposed ``users``
# column cannot leak secrets by accident.
_SENSITIVE_COLUMNS = frozenset({
    "hashed_password",
    "password_hash",
    "refresh_token",
    "access_token",
    "totp_secret",
    "telegram_chat_id",
    "bale_chat_id",
    "token_hash",
    "recovery_codes",
    "totp_ciphertext",
})

# Users.metadata contains MFA recovery material. Restrict this projection so
# adding new authentication columns cannot expose them in the admin browser.
_USER_VISIBLE = frozenset({
    "id", "username", "email", "full_name", "roles", "is_active", "is_verified",
    "last_login", "totp_enabled", "totp_confirmed_at", "mfa_method", "created_at", "updated_at",
})


def _serialize(val: Any) -> Any:
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, bytes):
        return f"<{len(val)} bytes>"
    return val


@router.get("", summary="List tables", description="List all database tables with row counts")
async def list_tables(
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[dict[str, Any]]:
    result = await session.execute(
        text("""
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
            ORDER BY table_name
        """)
    )
    all_tables = [row[0] for row in result.fetchall()]

    # Planner statistics give row estimates in ONE query. Never fall back to
    # COUNT(*) here: several very large tables have never been analysed, so
    # reltuples/relpages can be 0 and a "cheap" count becomes a multi-minute
    # full scan that blocks /data (observed on gold_currency_prices etc.).
    estimates: dict[str, tuple[int, int]] = {}
    try:
        # Include TimescaleDB chunks/partitions in both the row estimate and
        # the size estimate — the hypertable parent itself is often empty
        # (48 kB, reltuples=0) while its 192 chunks hold gigabytes. Without
        # this, a stale parent estimate would send COUNT(*) into a multi-minute
        # full scan across every chunk. relpages is catalog metadata (no file
        # I/O), unlike pg_total_relation_size() which took minutes here.
        stats = await session.execute(
            text("""
                WITH RECURSIVE parts AS (
                    SELECT c.oid AS root, c.relname AS name, c.oid AS child
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relkind = 'r'
                      AND NOT EXISTS (SELECT 1 FROM pg_inherits WHERE inhrelid = c.oid)
                    UNION ALL
                    SELECT p.root, p.name, i.inhrelid
                    FROM parts p
                    JOIN pg_inherits i ON i.inhparent = p.child
                )
                SELECT p.name,
                       GREATEST(SUM(COALESCE(s.n_live_tup, 0)),
                                MAX(CASE WHEN p.child = p.root
                                         THEN GREATEST(c.reltuples, 0) ELSE 0 END),
                                0)::bigint AS est,
                       (SUM(GREATEST(c.relpages, 0)) * 8192)::bigint AS bytes
                FROM parts p
                LEFT JOIN pg_stat_user_tables s ON s.relid = p.child
                LEFT JOIN pg_class c ON c.oid = p.child
                GROUP BY p.name
            """)
        )
        estimates = {row[0]: (int(row[1]), int(row[2])) for row in stats.fetchall()}
    except Exception:
        logger.debug("Table row estimates unavailable, showing 0")

    tables = []
    for t in all_tables:
        if not _SAFE_IDENTIFIER.match(t):
            continue
        # Always use planner statistics. A physical COUNT(*) here is unsafe on
        # this database: several very large tables have never been analysed
        # (reltuples/relpages = 0), so any size- or estimate-based gate can
        # still trigger a multi-minute full scan and block the whole page.
        # `approximate: true` tells the UI to render the count with "~".
        est, _size_bytes = estimates.get(t, (0, 0))
        tables.append({"name": t, "row_count": max(est, 0), "approximate": True})

    order_map = {name: i for i, name in enumerate(TABLE_ORDER)}
    tables.sort(key=lambda t: (order_map.get(t["name"], 999), t["name"]))

    return ApiResponse[dict[str, Any]](success=True, data={"tables": tables})


@router.get("/{table_name}", summary="Get table data", description="Get paginated data from any table")
async def get_table_data(
    table_name: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    search: str | None = Query(None, description="Search in text columns"),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[dict[str, Any]]:
    if not _SAFE_IDENTIFIER.fullmatch(table_name):
        return ApiResponse[dict[str, Any]](
            success=False, error={"message": "Invalid table name"}
        )
    check = await session.execute(
        text("""
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = 'public' AND table_name = :name
            )
        """),
        {"name": table_name},
    )
    if not check.scalar():
        return ApiResponse[dict[str, Any]](
            success=False, error={"message": f"Table '{table_name}' not found"}
        )

    cols_result = await session.execute(
        text("""
            SELECT column_name, data_type
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = :name
            ORDER BY ordinal_position
        """),
        {"name": table_name},
    )
    columns = [
        {"name": row[0], "type": row[1]}
        for row in cols_result.fetchall()
        if row[0] not in _SENSITIVE_COLUMNS and (table_name != "users" or row[0] in _USER_VISIBLE)
    ]

    relation = table(table_name, *(column(c["name"]) for c in columns), schema="public")
    count_query = select(func.count()).select_from(relation)
    fields = list(relation.c)
    if fields:
        data_query = select(*fields).select_from(relation)
    else:
        data_query = select(literal(1).label("row_marker")).select_from(relation)
    if search:
        matches = [
            cast(relation.c[c["name"]], String).ilike(f"%{search}%")
            for c in columns if c["type"] in ("text", "character varying", "varchar")
        ]
        if matches:
            predicate = or_(*matches)
            count_query = count_query.where(predicate)
            data_query = data_query.where(predicate)

    offset = (page - 1) * page_size
    total = (await session.execute(count_query)).scalar() or 0
    if fields:
        data_query = data_query.order_by(fields[0])
    data_result = await session.execute(data_query.limit(page_size).offset(offset))
    rows = [
        {
            key: value
            for key, value in row._mapping.items()
            if key in relation.c
        }
        for row in data_result.fetchall()
    ]

    for row in rows:
        for k, v in row.items():
            row[k] = _serialize(v)

    return ApiResponse[dict[str, Any]](
        success=True,
        data={
            "table": table_name,
            "columns": columns,
            "rows": rows,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": max(1, -(-total // page_size)),
        },
    )
