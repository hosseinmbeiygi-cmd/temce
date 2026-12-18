from pathlib import Path


def test_alert_equity_tenant_migration_is_additive_and_chained() -> None:
    path = Path("migrations/versions/0175_alert_equity_tenant_scope.py")
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert 'revision = "0175_alert_equity_tenant_scope"' in text
    assert 'down_revision = "0174_alert_engine_tenant_scope"' in text
    assert '"alert_equity_state"' in text
    assert "tenant_id" in text
    assert "drop_constraint" in text
    assert "drop_table" not in text
