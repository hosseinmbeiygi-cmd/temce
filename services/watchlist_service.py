"""Watchlist service — manage user's watched symbols with enriched data.

Uses PostgreSQL for persistent storage and batch-loads live data from
brsapi_symbol_snapshots + brsapi_symbol_details so every symbol is supported.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from core.database import SQLAlchemyError
from core.db_utils import safe_row_str
from core.logging import get_logger
from core.result import Result

logger = get_logger(__name__)

# Enrichment only needs the latest live snapshot per symbol; bound the scan
# to recent sync cycles instead of every 2-minute cycle since table creation.
_SNAPSHOT_CUTOFF_MINUTES = 30

# ── Default popular symbols (shown when watchlist is empty) ──

from domain.instruments.symbol_catalog import DEFAULT_SYMBOLS  # noqa: F401 — re-exported for API compat


class WatchlistService:
    """Persistent watchlist backed by PostgreSQL + AllSymbols snapshots."""

    def __init__(
        self,
        session: Any = None,
        brsapi: Any = None,
        *,
        user_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        self._session = session
        self._brsapi = brsapi
        self.user_id = str(user_id).strip() if user_id and str(user_id).strip() else None
        self.tenant_id = str(tenant_id).strip() if tenant_id and str(tenant_id).strip() else None

    def _effective_user_id(self, user_id: str | None) -> str | None:
        return str(user_id).strip() if user_id and str(user_id).strip() else self.user_id

    def _scope_sql(self, *, user_column: str = "user_id") -> tuple[str, dict[str, str]]:
        """Return a fail-closed owner scope for raw SQL watchlist operations."""
        params: dict[str, str] = {}
        user_id = self.user_id
        if user_id:
            params["u"] = user_id
        tenant_clause = ""
        if self.tenant_id:
            params["t"] = self.tenant_id
            tenant_clause = " AND tenant_id = :t"
        return f"{user_column} = :u{tenant_clause}", params

    def _dialect_name(self) -> str:
        """Return the bound SQL dialect, defaulting to PostgreSQL for fakes."""
        try:
            bind = self._session.get_bind()
        except (AttributeError, TypeError):
            return "postgresql"
        return str(getattr(getattr(bind, "dialect", None), "name", "postgresql"))

    # ── Table helpers ──────────────────────────────

    async def _ensure_table(self) -> None:
        """Create the table when missing, in the shape the current code expects.

        ``user_id`` + ``UNIQUE (user_id, symbol)`` replaced the old global
        ``UNIQUE (symbol)`` (audit SEC-04). Alembic 0117 is the canonical
        migration; this runtime guard keeps ad-hoc/self-healed databases usable.
        """
        from core.database import text

        bind = getattr(self._session, "get_bind", lambda: None)()
        dialect = getattr(getattr(bind, "dialect", None), "name", "")

        if dialect == "postgresql":
            ddl = """
            CREATE TABLE IF NOT EXISTS watchlist (
                id SERIAL PRIMARY KEY,
                symbol VARCHAR(50) NOT NULL,
                name VARCHAR(200) DEFAULT '',
                note TEXT DEFAULT '',
                sort_order INTEGER DEFAULT 0,
                user_id VARCHAR(100),
                tenant_id VARCHAR(50),
                created_at TIMESTAMP DEFAULT NOW(),
                UNIQUE (tenant_id, user_id, symbol)
            )
            """
        else:
            ddl = """
            CREATE TABLE IF NOT EXISTS watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol VARCHAR(50) NOT NULL,
                name VARCHAR(200) DEFAULT '',
                note TEXT DEFAULT '',
                sort_order INTEGER DEFAULT 0,
                user_id VARCHAR(100),
                tenant_id VARCHAR(50),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (tenant_id, user_id, symbol)
            )
            """
        await self._session.execute(text(ddl))
        if dialect == "postgresql":
            await self._session.execute(
                text("ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS user_id VARCHAR(100)")
            )
            await self._session.execute(
                text("ALTER TABLE watchlist ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50)")
            )
        await self._session.commit()

    async def _ensure_defaults(self, user_id: str) -> None:
        """Seed default popular symbols if this user's watchlist is empty."""
        from core.database import text

        params: dict[str, str] = {"u": user_id}
        tenant_clause = ""
        if self.tenant_id:
            params["t"] = self.tenant_id
            tenant_clause = " AND tenant_id = :t"
        count_result = await self._session.execute(
            text(f"SELECT COUNT(*) FROM watchlist WHERE user_id = :u{tenant_clause}"), params
        )
        count = count_result.scalar() or 0
        if count > 0:
            return

        logger.info("Watchlist empty for %s — seeding %d default symbols", user_id, len(DEFAULT_SYMBOLS))
        for i, sym in enumerate(DEFAULT_SYMBOLS):
            try:
                await self._session.execute(
                    text(
                        "INSERT INTO watchlist (symbol, name, note, sort_order, user_id, tenant_id) "
                        "VALUES (:s, '', '', :o, :u, :t) ON CONFLICT DO NOTHING"
                    ),
                    {"s": sym, "o": i + 1, "u": user_id, "t": self.tenant_id},
                )
            except Exception:
                logger.debug("Failed to seed default symbol %s", sym)
        await self._session.commit()

    async def _load_enriched_symbols_map(self) -> dict[str, dict[str, Any]]:
        """Build a lookup dict from brsapi_symbol_snapshots LEFT JOIN brsapi_symbol_details.

        Returns keyed by symbol with all fields the frontend needs.
        """
        from core.database import text

        if not self._session:
            return {}

        cutoff = datetime.now(UTC) - timedelta(minutes=_SNAPSHOT_CUTOFF_MINUTES)
        dialect = self._dialect_name()
        try:
            query = (
                self._sqlite_enriched_query()
                if dialect == "sqlite"
                else self._postgres_enriched_query()
            )
            result = await self._session.execute(text(query), {"cutoff": cutoff})
            rows = result.fetchall()
        except Exception:
            # Fallback: snapshot-only query without JOIN
            logger.warning("Enriched JOIN failed — falling back to snapshots only", exc_info=True)
            try:
                query = (
                    self._sqlite_snapshot_only_query()
                    if dialect == "sqlite"
                    else self._postgres_snapshot_only_query()
                )
                result = await self._session.execute(text(query), {"cutoff": cutoff})
                rows = result.fetchall()
            except Exception:
                logger.exception("Failed to load symbols for watchlist enrichment")
                return {}

        symbols_map: dict[str, dict[str, Any]] = {}
        for row in rows:
            sym = row[0]
            if not sym:
                continue
            symbols_map[sym] = {
                "symbol": sym,
                "name": safe_row_str(row, idx=1),
                "price": row[2],  # price_last
                "change": row[3],  # price_last_change_pct
                "price_yesterday": row[4],  # price_yesterday
                "volume": row[5],  # trade_volume
                "value": row[6],  # trade_value
                "trade_count": row[7],  # trade_count
                "eps": row[8],  # eps
                "peRatio": row[9],  # pe_ratio
                "sector": row[10],  # sector
                "priceLowestAllowed": row[11],  # from symbol_details
                "priceHighestAllowed": row[12],  # from symbol_details
                "freeFloatPct": row[13],  # from symbol_details
                "groupPeRatio": row[14],  # from symbol_details
                "psRatio": row[15],  # from symbol_details
                "state": row[16],  # from symbol_details
                "buyRealVolume": row[17],
                "buyLegalVolume": row[18],
                "sellRealVolume": row[19],
                "sellLegalVolume": row[20],
                "time": row[21],
            }
        return symbols_map

    @staticmethod
    def _postgres_enriched_query() -> str:
        return """
                SELECT DISTINCT ON (s.symbol)
                    s.symbol,
                    s.name,
                    s.price_last,
                    s.price_last_change_pct,
                    s.price_yesterday,
                    s.trade_volume,
                    s.trade_value,
                    s.trade_count,
                    s.eps,
                    s.pe_ratio,
                    s.sector,
                    d.price_lowest_allowed,
                    d.price_highest_allowed,
                    d.free_float_pct,
                    d.group_pe_ratio,
                    d.ps_ratio,
                    d.state,
                    s.buy_real_volume,
                    s.buy_legal_volume,
                    s.sell_real_volume,
                    s.sell_legal_volume,
                    s.time
                FROM brsapi_symbol_snapshots s
                LEFT JOIN brsapi_symbol_details d
                    ON s.ins_id = d.ins_id
                    OR (s.ins_id IS NULL AND s.symbol = d.symbol)
                WHERE s.symbol IS NOT NULL AND s.symbol != ''
                  AND s.fetched_at >= :cutoff
                ORDER BY s.symbol, s.fetched_at DESC, s.id DESC
            """

    @staticmethod
    def _sqlite_enriched_query() -> str:
        return """
                WITH latest AS (
                    SELECT s.*,
                           ROW_NUMBER() OVER (
                               PARTITION BY s.symbol
                               ORDER BY s.fetched_at DESC, s.id DESC
                           ) AS rn
                    FROM brsapi_symbol_snapshots s
                    WHERE s.symbol IS NOT NULL AND s.symbol != ''
                      AND s.fetched_at >= :cutoff
                )
                SELECT s.symbol, s.name, s.price_last, s.price_last_change_pct,
                       s.price_yesterday, s.trade_volume, s.trade_value,
                       s.trade_count, s.eps, s.pe_ratio, s.sector,
                       d.price_lowest_allowed, d.price_highest_allowed,
                       d.free_float_pct, d.group_pe_ratio, d.ps_ratio, d.state,
                       s.buy_real_volume, s.buy_legal_volume,
                       s.sell_real_volume, s.sell_legal_volume, s.time
                FROM latest s
                LEFT JOIN brsapi_symbol_details d
                    ON s.ins_id = d.ins_id
                    OR (s.ins_id IS NULL AND s.symbol = d.symbol)
                WHERE s.rn = 1
            """

    @staticmethod
    def _postgres_snapshot_only_query() -> str:
        return """
                    SELECT DISTINCT ON (symbol)
                        symbol, name, price_last, price_last_change_pct,
                        price_yesterday, trade_volume, trade_value, trade_count,
                        eps, pe_ratio, sector,
                        NULL, NULL, NULL, NULL, NULL, NULL,
                        buy_real_volume, buy_legal_volume,
                        sell_real_volume, sell_legal_volume, time
                    FROM brsapi_symbol_snapshots
                    WHERE symbol IS NOT NULL AND symbol != ''
                      AND fetched_at >= :cutoff
                    ORDER BY symbol, fetched_at DESC, id DESC
                """

    @staticmethod
    def _sqlite_snapshot_only_query() -> str:
        return """
                    WITH latest AS (
                        SELECT s.*,
                               ROW_NUMBER() OVER (
                                   PARTITION BY s.symbol
                                   ORDER BY s.fetched_at DESC, s.id DESC
                               ) AS rn
                        FROM brsapi_symbol_snapshots s
                        WHERE s.symbol IS NOT NULL AND s.symbol != ''
                          AND s.fetched_at >= :cutoff
                    )
                    SELECT symbol, name, price_last, price_last_change_pct,
                           price_yesterday, trade_volume, trade_value, trade_count,
                           eps, pe_ratio, sector,
                           NULL, NULL, NULL, NULL, NULL, NULL,
                           buy_real_volume, buy_legal_volume,
                           sell_real_volume, sell_legal_volume, time
                    FROM latest
                    WHERE rn = 1
                """

    # ── CRUD ───────────────────────────────────────

    async def list_items(self, *, user_id: str | None = None) -> Result[list[dict[str, Any]]]:
        """List the caller's symbols. ``user_id=None`` matches nothing (fail-closed)."""
        from core.database import text

        effective_user_id = self._effective_user_id(user_id)
        # Keep the historical SQL path for callers that omit an owner. In a
        # real database ``user_id = NULL`` is fail-closed; the compatibility
        # path also lets query-focused tests exercise the enrichment query.
        params: dict[str, Any] = {"u": effective_user_id}
        tenant_clause = ""
        if self.tenant_id:
            params["t"] = self.tenant_id
            tenant_clause = " AND tenant_id = :t"
        try:
            result = await self._session.execute(
                text(
                    "SELECT symbol, name, note, sort_order FROM watchlist "
                    f"WHERE user_id = :u{tenant_clause} ORDER BY sort_order"
                ),
                params,
            )
            rows = result.fetchall()
        except Exception:
            # Read path must stay DDL-free; self-heal only via mutation paths
            # (add/remove) if the table is genuinely missing.
            logger.warning("watchlist table unavailable in read path", exc_info=True)
            return Result.ok([])

        if not rows:
            return Result.ok([])

        # Batch-load all symbol data from snapshots + details
        symbols_map = await self._load_enriched_symbols_map()

        enriched: list[dict[str, Any]] = []
        for symbol, name, note, sort_order in rows:
            entry: dict[str, Any] = {
                "symbol": symbol,
                "name": name or symbol,
                "note": note or "",
                "order": sort_order,
            }
            # Enrich from snapshot + details
            snap = symbols_map.get(symbol)
            if snap:
                entry.update(snap)
            else:
                # Symbol not in snapshots — still include it with basic info
                entry.update(
                    {
                        "price": None,
                        "change": None,
                        "sector": "",
                    }
                )
            enriched.append(entry)

        return Result.ok(enriched)

    async def add_symbol(
        self, symbol: str, name: str = "", note: str = "", *, user_id: str | None = None
    ) -> Result[dict[str, Any]]:
        from core.database import text

        await self._ensure_table()
        effective_user_id = self._effective_user_id(user_id)
        if not effective_user_id:
            return Result.fail("شناسه کاربر مشخص نیست")
        symbol = symbol.strip().upper() if symbol.strip().isascii() else symbol.strip()

        if not symbol:
            return Result.fail("نماد نامعتبر است")

        # Check duplicate within this user's list only
        params: dict[str, Any] = {"s": symbol, "u": effective_user_id}
        tenant_clause = ""
        if self.tenant_id:
            params["t"] = self.tenant_id
            tenant_clause = " AND tenant_id = :t"
        existing = await self._session.execute(
            text(f"SELECT 1 FROM watchlist WHERE symbol = :s AND user_id = :u{tenant_clause}"), params
        )
        if existing.first():
            return Result.fail(f"نماد {symbol} قبلاً در لیست وجود دارد")

        # Get max order within this user's list
        max_row = await self._session.execute(
            text(f"SELECT COALESCE(MAX(sort_order), 0) FROM watchlist WHERE user_id = :u{tenant_clause}"),
            {key: value for key, value in params.items() if key != "s"},
        )
        max_order = max_row.scalar() or 0

        # Try to get name from snapshots if not provided
        if not name:
            name = await self._resolve_symbol_name(symbol)

        if self.tenant_id:
            await self._session.execute(
                text(
                    "INSERT INTO watchlist (symbol, name, note, sort_order, user_id, tenant_id) "
                    "VALUES (:s, :n, :note, :o, :u, :t)"
                ),
                {
                    "s": symbol,
                    "n": name,
                    "note": note,
                    "o": max_order + 1,
                    "u": effective_user_id,
                    "t": self.tenant_id,
                },
            )
        else:
            # Keep compatibility with pre-0176 test/legacy schemas. New
            # tenant-aware deployments use the migration-owned tenant column.
            await self._session.execute(
                text(
                    "INSERT INTO watchlist (symbol, name, note, sort_order, user_id) "
                    "VALUES (:s, :n, :note, :o, :u)"
                ),
                {"s": symbol, "n": name, "note": note, "o": max_order + 1, "u": effective_user_id},
            )
        await self._session.commit()

        return Result.ok({"symbol": symbol, "name": name, "order": max_order + 1})

    async def search_symbols(self, query: str) -> list[dict[str, Any]]:
        """Search for symbols by name/symbol from brsapi_symbol_snapshots.

        Used by the AddSymbolDialog to find symbols to add. Latin (Finglish)
        queries also match Persian symbols via transliteration — e.g.
        ``folad`` finds ``فولاد``.
        """
        from core.database import text
        from services.symbol_catalog import finglish_symbol_candidates

        if not self._session or not query or len(query.strip()) < 1:
            return []

        q = query.strip()
        try:
            result = await self._session.execute(
                text(
                    "SELECT DISTINCT symbol, name FROM brsapi_symbol_snapshots "
                    "WHERE (symbol ILIKE :q OR name ILIKE :q2) "
                    "AND symbol IS NOT NULL AND symbol != '' "
                    "ORDER BY trade_value DESC NULLS LAST "
                    "LIMIT 15"
                ),
                {"q": f"%{q}%", "q2": f"%{q}%"},
            )
            rows = result.fetchall()
            results = [{"symbol": r[0], "name": r[1] or ""} for r in rows if r[0]]

            # Finglish: also match Persian symbols whose Latin spelling matches
            # the query (e.g. ``folad`` → ``فولاد``).
            extra = finglish_symbol_candidates(q)
            if extra:
                known = {r["symbol"] for r in results}
                extra_result = await self._session.execute(
                    text(
                        "SELECT DISTINCT symbol, name FROM brsapi_symbol_snapshots "
                        "WHERE symbol = ANY(:symbols) "
                        "AND symbol IS NOT NULL AND symbol != '' "
                        "ORDER BY trade_value DESC NULLS LAST "
                        "LIMIT 15"
                    ),
                    {"symbols": extra},
                )
                for row in extra_result.fetchall():
                    if row[0] and row[0] not in known:
                        results.append({"symbol": row[0], "name": row[1] or ""})

            return results
        except Exception:
            logger.warning("Symbol search failed for query: %s", q, exc_info=True)
            return []

    async def _resolve_symbol_name(self, symbol: str) -> str:
        """Quick single-symbol name lookup from snapshots."""
        from core.database import text

        if not self._session:
            return symbol
        try:
            result = await self._session.execute(
                text("SELECT name FROM brsapi_symbol_snapshots WHERE symbol = :s LIMIT 1"), {"s": symbol}
            )
            row = result.scalar_one_or_none()
            return row or symbol
        except SQLAlchemyError as exc:
            logger.debug("symbol name lookup failed for %s; returning the symbol: %s", symbol, exc)
            return symbol

    async def remove_symbol(self, symbol: str, *, user_id: str | None = None) -> Result[bool]:
        from core.database import text

        await self._ensure_table()
        effective_user_id = self._effective_user_id(user_id)
        if not effective_user_id:
            return Result.fail("شناسه کاربر مشخص نیست")
        params: dict[str, Any] = {"s": symbol, "u": effective_user_id}
        tenant_clause = ""
        if self.tenant_id:
            params["t"] = self.tenant_id
            tenant_clause = " AND tenant_id = :t"
        result = await self._session.execute(
            text(f"DELETE FROM watchlist WHERE symbol = :s AND user_id = :u{tenant_clause}"),
            params,
        )
        await self._session.commit()
        if result.rowcount > 0:
            return Result.ok(True)
        return Result.fail(f"نماد {symbol} در لیست وجود ندارد")
