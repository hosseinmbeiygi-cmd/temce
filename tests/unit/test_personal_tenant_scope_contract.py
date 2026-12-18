from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

TABLES = {
    "symbol_alerts",
    "symbol_assessment_snapshots",
    "saved_filters",
    "pre_buy_sheets",
    "pre_buy_reviews",
}


def test_personal_resource_models_expose_nullable_tenant_scope() -> None:
    from models.base import Base

    for table_name in TABLES:
        table = Base.metadata.tables[table_name]
        assert "tenant_id" in table.c, table_name
        assert table.c.tenant_id.nullable is True
        assert table.c.tenant_id.type.length == 50


def test_personal_tenant_scope_migration_is_additive_and_non_backfilling() -> None:
    migration = Path(__file__).parents[2] / "migrations" / "versions" / "0186_personal_resource_tenant_scope.py"
    source = migration.read_text(encoding="utf-8")
    assert 'revision = "0186_personal_resource_tenant_scope"' in source
    assert 'down_revision = "0185_backtest_tenant_scope"' in source
    assert "ADD COLUMN IF NOT EXISTS tenant_id VARCHAR(50) NULL" in source
    assert "UPDATE " not in source.upper()
    assert "DROP TABLE" not in source.upper()
    for table_name in TABLES:
        assert f'"{table_name}"' in source


@pytest.mark.asyncio
async def test_pre_buy_owned_lookup_keeps_user_and_tenant_scope() -> None:
    from services.pre_buy_service import PreBuySheetService

    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session = SimpleNamespace(execute=AsyncMock(return_value=result))
    service = PreBuySheetService(session=session, tenant_id="tenant-a")

    assert await service.owned("user-a", 7) is None
    rendered = str(session.execute.await_args.args[0])
    assert "pre_buy_sheets.user_id" in rendered
    assert "pre_buy_sheets.tenant_id" in rendered


def test_pre_buy_private_scope_does_not_adopt_null_tenant_rows() -> None:
    from models.pre_buy import PreBuySheet
    from services.pre_buy_service import PreBuySheetService

    statement = PreBuySheetService(session=MagicMock(), tenant_id="tenant-a")._owner_scope(
        PreBuySheet,
        "user-a",
    )

    rendered = str(statement)
    assert "pre_buy_sheets.tenant_id" in rendered
    assert "pre_buy_sheets.tenant_id IS NULL" not in rendered

