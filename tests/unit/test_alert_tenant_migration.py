from __future__ import annotations

from importlib import util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "migrations" / "versions" / "0173_alert_tenant_scope.py"


def test_alert_tenant_migration_is_additive() -> None:
    spec = util.spec_from_file_location("_mig_0173", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.revision == "0173_alert_tenant_scope"
    assert module.down_revision == "0172_paper_trading_tenant_scope"
    source = MIGRATION.read_text(encoding="utf-8")
    assert 'sa.Column("tenant_id", sa.String(50), nullable=True)' in source
    assert 'op.create_index("ix_alerts_tenant_id"' in source
