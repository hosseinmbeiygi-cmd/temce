"""Add uniqueness guarantees that are proven safe on the private database.

Revision ID: 0197_safe_token_and_mapping_uniqueness
Revises: 0196_additive_scope_indexes
"""

from alembic import op

revision = "0197_safe_token_and_mapping_uniqueness"
down_revision = "0196_additive_scope_indexes"
branch_labels = None
depends_on = None


def _add_constraint_if_table_exists(name: str, table: str, columns: str) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL
               AND to_regclass('public.{name}') IS NULL
               AND NOT EXISTS (
                   SELECT 1 FROM pg_constraint
                   WHERE conname = '{name}'
                     AND conrelid = 'public.{table}'::regclass
               )
            THEN
                EXECUTE 'ALTER TABLE public.{table} '
                        'ADD CONSTRAINT {name} UNIQUE ({columns})';
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    _add_constraint_if_table_exists(
        "uq_account_mapping", "account_mappings", "source_label, industry_scope"
    )
    _add_constraint_if_table_exists("uq_api_keys_token_hash", "api_keys", "token_hash")
    _add_constraint_if_table_exists(
        "uq_user_sessions_token_hash", "user_sessions", "token_hash"
    )


def downgrade() -> None:
    for name, table in (
        ("uq_user_sessions_token_hash", "user_sessions"),
        ("uq_api_keys_token_hash", "api_keys"),
        ("uq_account_mapping", "account_mappings"),
    ):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE 'ALTER TABLE public.{table} '
                            'DROP CONSTRAINT IF EXISTS {name}';
                END IF;
            END $$;
            """
        )
