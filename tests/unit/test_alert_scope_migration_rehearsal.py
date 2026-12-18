"""Regression checks for migration behavior on the TEMCE legacy schema."""

import importlib
from unittest.mock import patch

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from models.alert_engine import AlertEngineSettingsModel, AlertMonitorModel, AlertNotificationModel


@pytest.mark.parametrize("revision", ("0181_canonical_instrument_links_batch2", "0182_canonical_instrument_links_batch3"))
@pytest.mark.parametrize("operation", ("upgrade", "downgrade"))
def test_canonical_revision_guards_every_ddl_with_table_relkind(revision, operation):
    module = importlib.import_module(f"migrations.versions.{revision}")
    with patch.object(module.op, "execute") as execute:
        getattr(module, operation)()
    assert execute.call_count == len(module.CANONICAL_LINK_TABLES)
    for call in execute.call_args_list:
        sql = call.args[0]
        assert sql.index("relkind IN ('r', 'p')") < sql.index("ALTER TABLE public.")
        assert "to_regclass('public." in sql
        assert "END IF;" in sql


def test_alert_metadata_keeps_named_constraints_and_null_scope_unique():
    pg = postgresql.dialect()
    monitor_index = next(
        idx for idx in AlertMonitorModel.__table__.indexes if idx.name == "uq_alert_monitors_active"
    )
    monitor_sql = str(CreateIndex(monitor_index).compile(dialect=pg))
    assert "NULLS NOT DISTINCT WHERE status = 'active'" in monitor_sql
    for model, name in (
        (AlertNotificationModel, "uq_alert_notifications_dedupe"),
        (AlertEngineSettingsModel, "uq_alert_engine_settings_version"),
    ):
        sql = str(CreateTable(model.__table__).compile(dialect=pg))
        assert f"CONSTRAINT {name} UNIQUE NULLS NOT DISTINCT" in sql


def test_alert_fix_is_atomic_and_does_not_remove_rows():
    module = importlib.import_module("migrations.versions.0195_alert_null_scope_uniqueness")
    with patch.object(module.op, "execute") as execute:
        module.upgrade()
    statements = [call.args[0] for call in execute.call_args_list]
    assert next(i for i, sql in enumerate(statements) if sql.startswith("LOCK TABLE")) < next(
        i for i, sql in enumerate(statements) if "DROP INDEX" in sql
    )
    assert sum("NULLS NOT DISTINCT" in sql for sql in statements) == 3
    assert not any(word in sql for sql in statements for word in ("DELETE FROM", "TRUNCATE", "COMMIT"))
