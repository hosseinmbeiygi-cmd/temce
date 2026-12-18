"""Make alert-engine equity high-water marks tenant-aware.

The old primary key was ``(user_id, book)``. Legacy rows keep a NULL tenant
and are protected by a partial unique index; new API rows use the tenant-aware
partial index. No tenant is inferred from the user id.
"""

import sqlalchemy as sa
from alembic import op

revision = "0175_alert_equity_tenant_scope"
down_revision = "0174_alert_engine_tenant_scope"
branch_labels = None
depends_on = None

_TABLE = "alert_equity_state"
_LEGACY_INDEX = "uq_alert_equity_state_legacy"
_TENANT_INDEX = "uq_alert_equity_state_tenant"
_TENANT_INDEX_PLAIN = "ix_alert_equity_state_tenant_id"


def _columns() -> set[str]:
    return {item["name"] for item in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def _indexes() -> set[str]:
    return {item["name"] for item in sa.inspect(op.get_bind()).get_indexes(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _TABLE not in set(inspector.get_table_names()):
        return

    if "tenant_id" not in _columns():
        op.add_column(_TABLE, sa.Column("tenant_id", sa.String(50), nullable=True))

    indexes = _indexes()
    primary_key = inspector.get_pk_constraint(_TABLE).get("name")
    if primary_key:
        op.drop_constraint(primary_key, _TABLE, type_="primary")

    if _LEGACY_INDEX not in indexes:
        op.create_index(
            _LEGACY_INDEX, _TABLE, ["user_id", "book"], unique=True,
            postgresql_where=sa.text("tenant_id IS NULL"),
        )
    if _TENANT_INDEX not in indexes:
        op.create_index(
            _TENANT_INDEX, _TABLE, ["tenant_id", "user_id", "book"], unique=True,
            postgresql_where=sa.text("tenant_id IS NOT NULL"),
        )
    if _TENANT_INDEX_PLAIN not in indexes:
        op.create_index(_TENANT_INDEX_PLAIN, _TABLE, ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _TABLE not in set(inspector.get_table_names()):
        return

    duplicate = bind.execute(sa.text(
        "SELECT 1 FROM alert_equity_state GROUP BY user_id, book HAVING COUNT(*) > 1 LIMIT 1"
    )).first()
    if duplicate:
        raise RuntimeError(
            "Cannot downgrade 0175: tenant-scoped equity states cannot be collapsed "
            "without losing a tenant's high-water mark."
        )

    indexes = _indexes()
    for name in (_LEGACY_INDEX, _TENANT_INDEX, _TENANT_INDEX_PLAIN):
        if name in indexes:
            op.drop_index(name, table_name=_TABLE)

    columns = _columns()
    if "tenant_id" in columns:
        op.drop_column(_TABLE, "tenant_id")
    op.create_primary_key("alert_equity_state_pkey", _TABLE, ["user_id", "book"])
