"""Add tenant scope to the alert-engine persistence tables.

Legacy rows deliberately remain nullable. New API writes carry the trusted tenant
context; no tenant is inferred or backfilled from user ids.
"""

import sqlalchemy as sa
from alembic import op

revision = "0174_alert_engine_tenant_scope"
down_revision = "0173_alert_tenant_scope"
branch_labels = None
depends_on = None

_TABLES = (
    "alert_monitors",
    "alert_analyses",
    "alert_notifications",
    "alert_engine_settings",
    "alert_ledger_entries",
)


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    for table in _TABLES:
        if table not in tables:
            continue
        if "tenant_id" not in _columns(table):
            op.add_column(table, sa.Column("tenant_id", sa.String(50), nullable=True))
        index_name = f"ix_{table}_tenant_id"
        if index_name not in _indexes(table):
            op.create_index(index_name, table, ["tenant_id"])

    if "alert_monitors" in tables:
        indexes = _indexes("alert_monitors")
        if "uq_alert_monitors_active" in indexes:
            op.drop_index("uq_alert_monitors_active", table_name="alert_monitors")
        if "uq_alert_monitors_active" not in _indexes("alert_monitors"):
            op.create_index(
                "uq_alert_monitors_active",
                "alert_monitors",
                ["tenant_id", "user_id", "symbol"],
                unique=True,
                postgresql_where=sa.text("status = 'active'"),
            )

    if "alert_notifications" in tables:
        constraints = {item["name"] for item in inspector.get_unique_constraints("alert_notifications")}
        if "uq_alert_notifications_dedupe" in constraints:
            op.drop_constraint("uq_alert_notifications_dedupe", "alert_notifications", type_="unique")
        constraints = {item["name"] for item in sa.inspect(bind).get_unique_constraints("alert_notifications")}
        if "uq_alert_notifications_dedupe" not in constraints:
            op.create_unique_constraint(
                "uq_alert_notifications_dedupe", "alert_notifications",
                ["tenant_id", "user_id", "dedupe_key"],
            )

    if "alert_engine_settings" in tables:
        constraints = {item["name"] for item in inspector.get_unique_constraints("alert_engine_settings")}
        if "uq_alert_engine_settings_version" in constraints:
            op.drop_constraint("uq_alert_engine_settings_version", "alert_engine_settings", type_="unique")
        constraints = {item["name"] for item in sa.inspect(bind).get_unique_constraints("alert_engine_settings")}
        if "uq_alert_engine_settings_version" not in constraints:
            op.create_unique_constraint(
                "uq_alert_engine_settings_version", "alert_engine_settings",
                ["tenant_id", "user_id", "version"],
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "alert_notifications" in tables:
        constraints = {item["name"] for item in inspector.get_unique_constraints("alert_notifications")}
        if "uq_alert_notifications_dedupe" in constraints:
            op.drop_constraint("uq_alert_notifications_dedupe", "alert_notifications", type_="unique")
        op.create_unique_constraint(
            "uq_alert_notifications_dedupe", "alert_notifications", ["user_id", "dedupe_key"]
        )
    if "alert_engine_settings" in tables:
        constraints = {item["name"] for item in inspector.get_unique_constraints("alert_engine_settings")}
        if "uq_alert_engine_settings_version" in constraints:
            op.drop_constraint("uq_alert_engine_settings_version", "alert_engine_settings", type_="unique")
        op.create_unique_constraint(
            "uq_alert_engine_settings_version", "alert_engine_settings", ["user_id", "version"]
        )
    if "alert_monitors" in tables:
        indexes = _indexes("alert_monitors")
        if "uq_alert_monitors_active" in indexes:
            op.drop_index("uq_alert_monitors_active", table_name="alert_monitors")
        op.create_index(
            "uq_alert_monitors_active", "alert_monitors", ["user_id", "symbol"], unique=True,
            postgresql_where=sa.text("status = 'active'"),
        )

    for table in reversed(_TABLES):
        if table not in tables or "tenant_id" not in _columns(table):
            continue
        index_name = f"ix_{table}_tenant_id"
        if index_name in _indexes(table):
            op.drop_index(index_name, table_name=table)
        op.drop_column(table, "tenant_id")
