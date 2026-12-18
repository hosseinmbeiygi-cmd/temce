"""NAV universe discovery and sector/name helper regressions."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brsapi.services.sync_service import (
    BrsApiSyncService,
    _dedupe_symbols,
    _normalize_persian,
    fund_sector_sql_condition,
    is_fund_sector,
)

# ── Helpers ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_catalog_and_snapshot_candidates_must_pass_canonical_eligibility(monkeypatch):
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[
        iter([("CATALOG-FUND",), ("NO-ID",)]),
        iter([("NEW-ETF",), ("NO-ID",), ("NOT-A-FUND",), ("",)]),
    ])
    eligibility = AsyncMock(return_value={"CATALOG-FUND", "NEW-ETF"})
    monkeypatch.setattr("brsapi.nav_policy.fund_nav_symbols", eligibility)

    result = await BrsApiSyncService()._get_fund_symbols(session)

    assert result == ["CATALOG-FUND", "NEW-ETF"]
    eligibility.assert_awaited_once_with(session, ["CATALOG-FUND", "NO-ID", "NEW-ETF", "NOT-A-FUND"])


@pytest.mark.asyncio
async def test_fund_discovery_uses_small_instrument_master_not_large_snapshots(monkeypatch):
    session = MagicMock()
    session.execute = AsyncMock(side_effect=[iter([("CATALOG-FUND",)]), iter([("MASTER-ETF",)])])
    eligibility = AsyncMock(return_value={"CATALOG-FUND", "MASTER-ETF"})
    monkeypatch.setattr("brsapi.nav_policy.fund_nav_symbols", eligibility)

    result = await BrsApiSyncService()._get_fund_symbols(session)

    assert result == ["CATALOG-FUND", "MASTER-ETF"]
    sql = str(session.execute.await_args_list[1].args[0])
    assert "instrument_master" in sql
    assert "brsapi_symbol_snapshots" not in sql


@pytest.mark.asyncio
async def test_discovery_unavailable_does_not_invent_funds():
    from sqlalchemy.exc import SQLAlchemyError

    session = MagicMock()
    session.execute = AsyncMock(side_effect=SQLAlchemyError("catalog unavailable"))
    assert await BrsApiSyncService()._get_fund_symbols(session) == []


class TestNormalizePersian:
    def test_arabic_yeh_to_persian(self):
        assert _normalize_persian("بيدار") == "بیدار"

    def test_arabic_kaf_to_persian(self):
        assert _normalize_persian("كريم") == "کریم"

    def test_already_persian(self):
        assert _normalize_persian("بیدار") == "بیدار"

    def test_empty_string(self):
        assert _normalize_persian("") == ""


class TestDedupeSymbols:
    def test_removes_duplicates(self):
        assert _dedupe_symbols(["A", "A", "B"]) == ["A", "B"]

    def test_strips_whitespace(self):
        assert _dedupe_symbols(["  A  ", "A"]) == ["A"]

    def test_drops_empty_and_none(self):
        assert _dedupe_symbols(["A", "", None, "  ", "B"]) == ["A", "B"]

    def test_preserves_order(self):
        assert _dedupe_symbols(["C", "A", "B", "A"]) == ["C", "A", "B"]


# ── Fund-sector classification ─────────────────────────────────────────────


class TestIsFundSector:
    def test_accepts_fund_and_etf_sectors(self):
        assert is_fund_sector("صندوق سهامی اهرم")
        assert is_fund_sector("ETF الماس")
        assert is_fund_sector("Equity Fund")

    def test_rejects_insurance_pension_sectors(self):
        # These sectors contain "صندوق" but are not tradable funds.
        assert not is_fund_sector("بیمه و صندوق بازنشستگی")
        assert not is_fund_sector("صندوق بازنشستگی تکمیلی")
        assert not is_fund_sector("بیمه ایران")

    def test_rejects_non_fund_sectors(self):
        assert not is_fund_sector("فلزات اساسی")
        assert not is_fund_sector("بانک ملت")
        assert not is_fund_sector("")
        assert not is_fund_sector(None)


class TestFundSectorSqlCondition:
    def _compiled(self) -> str:
        from sqlalchemy import select
        from sqlalchemy.dialects import postgresql

        from brsapi.models import SymbolSnapshotModel

        stmt = select(SymbolSnapshotModel.symbol).where(
            fund_sector_sql_condition(SymbolSnapshotModel.sector)
        )
        return str(
            stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
        )

    def test_compiled_sql_excludes_insurance_and_pension(self):
        sql = self._compiled()
        assert "بیمه" in sql
        assert "بازنشستگی" in sql
        # The old single-condition query only filtered "بیمه", so this is the
        # regression guard for the "صندوق بازنشستگی تکمیلی" leak.
        assert sql.count("NOT ILIKE") >= 2

    def test_compiled_sql_matches_funds(self):
        sql = self._compiled()
        assert "صندوق" in sql
        assert "fund" in sql
        assert "etf" in sql

    @pytest.mark.asyncio
    async def test_condition_executes_against_real_rows(self):
        """Run the generated SQL against SQLite to prove pension rows are filtered."""
        from sqlalchemy import column, table, text
        from sqlalchemy.ext.asyncio import create_async_engine

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        symbols_table = table("symbols", column("symbol"), column("sector"))
        rows = [
            ("اهرم", "صندوق سهامی اهرم"),
            ("بیمه1", "بیمه و صندوق بازنشستگی"),
            ("بیمه2", "صندوق بازنشستگی تکمیلی"),
            ("فملی", "فلزات اساسی"),
        ]

        async with engine.begin() as conn:
            await conn.execute(
                text("CREATE TABLE symbols (symbol TEXT, sector TEXT)")
            )
            await conn.execute(
                symbols_table.insert(),
                [{"symbol": s, "sector": sec} for s, sec in rows],
            )
            result = await conn.execute(
                symbols_table.select()
                .with_only_columns(symbols_table.c.symbol)
                .where(fund_sector_sql_condition(symbols_table.c.sector))
            )
            returned = {row[0] for row in result.fetchall()}

        await engine.dispose()
        assert returned == {"اهرم"}

    @pytest.mark.asyncio
    async def test_nav_symbol_query_uses_shared_condition(self):
        """``_get_fund_symbols`` must build its sector query from the shared rule."""
        from sqlalchemy.dialects import postgresql

        captured: dict[str, object] = {}
        session = MagicMock()
        result = MagicMock()
        result.fetchall.return_value = []

        async def execute(stmt, *args, **kwargs):
            captured["stmt"] = stmt
            return result

        session.execute = execute

        with patch(
            "brsapi.services.sync_service.fund_sector_sql_condition",
            wraps=fund_sector_sql_condition,
        ) as spy:
            await BrsApiSyncService()._get_fund_symbols(session)

        assert spy.called, "NAV symbol query must use the shared fund-sector condition"
        sql = str(
            captured["stmt"].compile(  # type: ignore[union-attr]
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
        assert "بازنشستگی" in sql
        assert "بیمه" in sql
