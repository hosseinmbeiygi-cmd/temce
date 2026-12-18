"""Preserve alert uniqueness for accounts that have no tenant.

Replace indexes/constraints transactionally, not data. Existing duplicate rows
make the stricter index fail and the upgrade roll back; do not guess an owner
or delete alerts to make deployment pass. Keep named conflict targets stable.
"""

from alembic import op

revision = "0195_alert_null_scope_uniqueness"
down_revision = "0194_instrument_scope_columns"
branch_labels = None
depends_on = None

_UNIQUES = (
    ("alert_notifications", "uq_alert_notifications_dedupe", "tenant_id, user_id, dedupe_key"),
    ("alert_engine_settings", "uq_alert_engine_settings_version", "tenant_id, user_id, version"),
)


def _replace(*, equal_nulls: bool) -> None:
    nulls = " NULLS NOT DISTINCT" if equal_nulls else ""
    op.execute("SET LOCAL lock_timeout TO '5s'")
    # Acquire in stable order and hold through both halves of the replacement.
    op.execute(
        "LOCK TABLE public.alert_monitors, public.alert_notifications, "
        "public.alert_engine_settings IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("DROP INDEX public.uq_alert_monitors_active")
    op.execute(
        "CREATE UNIQUE INDEX uq_alert_monitors_active ON public.alert_monitors "
        f"(tenant_id, user_id, symbol){nulls} WHERE status = 'active'"
    )
    for table, name, columns in _UNIQUES:
        op.execute(
            f"ALTER TABLE public.{table} DROP CONSTRAINT {name}, "
            f"ADD CONSTRAINT {name} UNIQUE{nulls} ({columns})"
        )


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF current_setting('server_version_num')::integer < 150000 THEN
                RAISE EXCEPTION 'Alert tenant uniqueness requires PostgreSQL 15 or newer';
            END IF;
        END $$;
        """
    )
    _replace(equal_nulls=True)


def downgrade() -> None:
    _replace(equal_nulls=False)
