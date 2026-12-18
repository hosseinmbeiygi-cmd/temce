from pathlib import Path


def test_alert_engine_tenant_migration_is_additive_and_chained() -> None:
    path = Path("migrations/versions/0174_alert_engine_tenant_scope.py")
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert 'revision = "0174_alert_engine_tenant_scope"' in text
    assert 'down_revision = "0173_alert_tenant_scope"' in text
    for table in (
        "alert_monitors", "alert_analyses", "alert_notifications",
        "alert_engine_settings", "alert_ledger_entries",
    ):
        assert f'"{table}"' in text
    assert "add_column" in text
    assert "drop_table" not in text
