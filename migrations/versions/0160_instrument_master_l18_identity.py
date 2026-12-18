"""Use provider identity, not a symbol/market guess, as the master key.

The same ``l18`` can legitimately occur more than once in a provider feed
(for example across instrument variants or stale historical classifications).
The immutable provider id is the identity; ``(l18, market)`` remains a lookup
index only.  This migration changes no rows and deletes no table.
"""

from __future__ import annotations

from alembic import op

revision = "0160"
down_revision = "0159"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE instrument_master "
        "DROP CONSTRAINT IF EXISTS uq_instrument_master_l18_market"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_instrument_master_l18_market "
        "ON instrument_master (l18, market)"
    )


def downgrade() -> None:
    raise RuntimeError(
        "No automatic downgrade: restoring l18/market uniqueness could reject "
        "valid provider identities and requires an explicit duplicate audit."
    )
