"""Symbol search API — lightweight, DB-free symbol lookup for the frontend.

The main ``/instruments`` endpoints query PostgreSQL. This router provides
``GET /symbols/search`` (and ``GET /symbols``) backed by the static
:mod:`services.symbol_catalog` so the frontend can find symbols even when the
database is unreachable, empty, or still seeding.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import text

from core import database
from core.logging import get_logger
from domain.instruments.symbol_catalog import normalize_search_text, search_rank
from schemas.common.responses import ApiResponse
from services.symbol_catalog import all_symbols, search, sector_summary

logger = get_logger(__name__)

router = APIRouter()


_DB_LOOKUP_TIMEOUT_SECONDS = 1.2
_SEARCH_SQL = (
    "SELECT DISTINCT ON (symbol) symbol, COALESCE(name, '') AS name, sector "
    "FROM {table} WHERE {window} "
    "(translate(symbol, :src, :dst) ILIKE :pat ESCAPE '!' "
    "OR translate(name, :src, :dst) ILIKE :pat ESCAPE '!') "
    "ORDER BY symbol, fetched_at DESC LIMIT :lim"
)


async def _enrich_symbols(query: str, limit: int) -> list[dict[str, str]]:
    # Do not initialise or ping a missing PostgreSQL connection solely to serve search.
    if database.async_session_factory is None:
        return []
    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    params = {
        "pat": f"%{escaped}%", "lim": limit * 3,
        "src": "\u064a\u0649\u0643\u200c\u200d", "dst": "\u06cc\u06cc\u06a9  ",
    }
    results: dict[str, dict[str, str]] = {}
    async with asyncio.timeout(_DB_LOOKUP_TIMEOUT_SECONDS):
        async with database.session_scope(readonly=True) as session:
            for table, window in (
                ("brsapi_symbol_details", ""),
                ("brsapi_symbol_snapshots", "fetched_at > now() - interval '24 hours' AND "),
            ):
                rows = (await session.execute(text(_SEARCH_SQL.format(table=table, window=window)),
                                              params)).mappings().all()
                for row in rows:
                    results.setdefault(row["symbol"], {
                        "symbol": row["symbol"], "name": row["name"], "sector": row["sector"] or "",
                    })
                if len(results) >= limit:
                    break
    return list(results.values())


@router.get(
    "/search",
    summary="Search symbols",
    description="Rank symbols or names; use the static catalog when the database is unavailable.",
)
async def search_symbols(
    q: str = Query(..., min_length=1, max_length=96, description="Search query (symbol or name)"),
    limit: int = Query(25, ge=1, le=200, description="Maximum number of results"),
) -> ApiResponse[list[dict[str, Any]]]:
    query = normalize_search_text(q)
    if not query:
        return ApiResponse[list[dict[str, Any]]](success=True, data=[])
    static = search(query, limit=limit)
    found = {r["symbol"]: dict(r) for r in static}
    if not (limit == 1 and static and search_rank(query, static[0]["symbol"], static[0]["name"]) == 0):
        try:
            for row in await _enrich_symbols(query, limit):
                entry = found.setdefault(row["symbol"], row)
                for field in ("name", "sector"):
                    if not entry[field]:
                        entry[field] = row[field]
        except Exception as exc:  # noqa: BLE001 - Static results remain available.
            logger.debug("online symbol enrichment unavailable", reason=type(exc).__name__)
    results = sorted(found.values(), key=lambda row: search_rank(query, row["symbol"], row["name"]))
    return ApiResponse[list[dict[str, Any]]](success=True, data=results[:limit])


@router.get(
    "",
    summary="List all symbols (static catalog)",
    description="Return the full static symbol catalog (symbol/name/sector).",
)
async def list_symbols(
    limit: int = Query(1000, ge=1, le=5000, description="Maximum number of results"),
) -> ApiResponse[list[dict[str, Any]]]:
    results = all_symbols()[:limit]
    return ApiResponse[list[dict[str, Any]]](success=True, data=results)


@router.get(
    "/sectors",
    summary="List symbol sectors with counts",
    description=(
        "Aggregate the static symbol catalog into the market sectors "
        "(سهام، طلا و سکه، ارز، رمزارز، کامودیتی، بورس کالا، صندوق) with the "
        "number of symbols in each, ordered by count descending."
    ),
)
async def list_sectors() -> ApiResponse[list[dict[str, Any]]]:
    return ApiResponse[list[dict[str, Any]]](success=True, data=sector_summary())
