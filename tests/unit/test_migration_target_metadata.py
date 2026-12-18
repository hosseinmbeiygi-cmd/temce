from __future__ import annotations


def test_alembic_target_metadata_includes_brsapi_tables() -> None:
    from migrations.target_metadata import TARGET_METADATA

    table_names = {
        table.name
        for metadata in TARGET_METADATA
        for table in metadata.tables.values()
    }

    assert "brsapi_symbol_snapshots" in table_names
    assert "brsapi_codal_announcements" in table_names
    assert "brsapi_commodity_prices" in table_names


def test_alembic_target_metadata_has_no_duplicate_table_keys() -> None:
    from migrations.target_metadata import TARGET_METADATA

    names = [
        table.name
        for metadata in TARGET_METADATA
        for table in metadata.tables.values()
    ]

    assert len(names) == len(set(names))
