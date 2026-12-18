from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).parents[2]
    / "migrations"
    / "versions"
    / "0161_codal_attachment_instrument_id.py"
)


def test_codal_attachment_scope_migration_is_additive() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "DROP TABLE" not in source.upper()
    assert "ADD COLUMN IF NOT EXISTS instrument_id" in source
    assert "CREATE INDEX IF NOT EXISTS ix_brsapi_codal_attachments_instrument_id" in source


def test_codal_attachment_scope_migration_does_not_guess_backfill() -> None:
    source = MIGRATION.read_text(encoding="utf-8")

    assert "UPDATE brsapi_codal_attachments" not in source
    assert "No automatic downgrade" in source

