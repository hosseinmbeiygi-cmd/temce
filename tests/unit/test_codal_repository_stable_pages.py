from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from repositories.codal_repository import CodalRepository


@pytest.mark.parametrize("route", ["list", "symbol", "instrument"])
async def test_postgres_statement_paginates_with_nulls_last_and_unique_tie_breaker(route):
    calls = []

    class EmptyReadOnlySession:
        async def execute(self, statement):
            calls.append(statement.compile(dialect=postgresql.dialect()))
            return SimpleNamespace(scalar=lambda: 0, scalars=lambda: SimpleNamespace(all=list))

    repo = CodalRepository(session=EmptyReadOnlySession())
    if route == "symbol":
        response = await repo.get_by_symbol("فولاد", page=2, page_size=20)
    elif route == "instrument":
        response = await repo.get_by_instrument("10001", page=2, page_size=20)
    else:
        response = await repo.list(page=2, page_size=20)

    assert response.success
    assert len(calls) == 2
    sql = " ".join(str(calls[1]).split())
    assert (
        "ORDER BY codal_reports.publish_date DESC NULLS LAST, "
        "codal_reports.created_at DESC NULLS LAST, codal_reports.id DESC" in sql
    )
    assert "LIMIT" in sql and "OFFSET" in sql
    assert list(calls[1].params.values()).count(20) == 2  # page 2: one page offset
