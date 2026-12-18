from __future__ import annotations

from sqlalchemy.dialects import postgresql

from repositories.codal_attachment_repository import (
    codal_attachment_reconciliation_statement,
)


def test_attachment_reconciliation_is_parent_and_master_scoped() -> None:
    statement = codal_attachment_reconciliation_statement()
    sql = str(
        statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )

    assert "brsapi_codal_attachments" in sql
    assert "brsapi_codal_announcements" in sql
    assert "instrument_master" in sql
    assert "completeness_status" in sql
    assert "complete" in sql
    assert "partial" in sql


def test_attachment_reconciliation_never_uses_symbol_only() -> None:
    statement = codal_attachment_reconciliation_statement()
    sql = str(statement.compile(dialect=postgresql.dialect())).lower()

    assert "symbol" not in sql
    assert "ins_id" in sql

