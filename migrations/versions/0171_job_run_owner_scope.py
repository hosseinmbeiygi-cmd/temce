"""Add optional owner and tenant scope to job lifecycle rows.

Revision ID: 0171_job_run_owner_scope
Revises: 0170
"""

import sqlalchemy as sa
from alembic import op

revision = "0171_job_run_owner_scope"
down_revision = "0170"
branch_labels = None
depends_on = None


def _has_column(inspector, table: str, column: str) -> bool:
    return column in {item["name"] for item in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "job_runs" not in inspector.get_table_names():
        return
    if not _has_column(inspector, "job_runs", "owner_id"):
        op.add_column("job_runs", sa.Column("owner_id", sa.String(50), nullable=True))
    if not _has_column(inspector, "job_runs", "tenant_id"):
        op.add_column("job_runs", sa.Column("tenant_id", sa.String(50), nullable=True))
    inspector = sa.inspect(bind)
    existing_indexes = {item["name"] for item in inspector.get_indexes("job_runs")}
    if "ix_job_runs_owner_id" not in existing_indexes:
        op.create_index("ix_job_runs_owner_id", "job_runs", ["owner_id"])
    if "ix_job_runs_tenant_id" not in existing_indexes:
        op.create_index("ix_job_runs_tenant_id", "job_runs", ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "job_runs" not in inspector.get_table_names():
        return
    indexes = {item["name"] for item in inspector.get_indexes("job_runs")}
    if "ix_job_runs_tenant_id" in indexes:
        op.drop_index("ix_job_runs_tenant_id", table_name="job_runs")
    if "ix_job_runs_owner_id" in indexes:
        op.drop_index("ix_job_runs_owner_id", table_name="job_runs")
    inspector = sa.inspect(bind)
    if _has_column(inspector, "job_runs", "tenant_id"):
        op.drop_column("job_runs", "tenant_id")
    if _has_column(inspector, "job_runs", "owner_id"):
        op.drop_column("job_runs", "owner_id")

