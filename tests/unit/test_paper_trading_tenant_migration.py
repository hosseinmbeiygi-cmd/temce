from __future__ import annotations

from importlib import util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "migrations" / "versions" / "0172_paper_trading_tenant_scope.py"


def _load_migration():
    spec = util.spec_from_file_location("_mig_0172", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_paper_trading_tenant_migration_is_additive() -> None:
    module = _load_migration()

    assert module.revision == "0172_paper_trading_tenant_scope"
    assert module.down_revision == "0171_job_run_owner_scope"
    source = MIGRATION.read_text(encoding="utf-8")
    for table in ("paper_signal_snapshots", "paper_trades", "paper_equity_history"):
        assert f'"{table}"' in source
    assert 'sa.Column("tenant_id", sa.String(50), nullable=True)' in source
    assert 'op.create_index(f"ix_{table}_tenant_id"' in source
