from __future__ import annotations

from migrations.alembic_compat import (
    should_skip_existing_runtime_column_add,
    should_skip_existing_runtime_index_create,
    should_skip_existing_runtime_table_create,
)


def test_known_runtime_column_can_be_skipped_when_already_present() -> None:
    assert should_skip_existing_runtime_column_add(
        "decision_results", "created_at", {"created_at", "status"}
    ) is True


def test_unknown_or_different_column_is_never_skipped() -> None:
    assert should_skip_existing_runtime_column_add(
        "decision_results", "owner_id", {"owner_id"}
    ) is False
    assert should_skip_existing_runtime_column_add(
        "users", "created_at", {"created_at"}
    ) is False


def test_known_runtime_table_can_be_skipped_when_all_columns_exist() -> None:
    assert should_skip_existing_runtime_table_create(
        "generation_batches",
        {"id", "status", "created_at"},
        {"id", "status", "created_at", "updated_at"},
    ) is True


def test_symbol_relations_is_a_known_legacy_runtime_table() -> None:
    assert should_skip_existing_runtime_table_create(
        "symbol_relations",
        {"id", "symbol_a", "symbol_b", "created_at"},
        {"id", "symbol_a", "symbol_b", "relation_type", "created_at"},
    ) is True


def test_known_runtime_table_is_not_skipped_when_a_column_is_missing() -> None:
    assert should_skip_existing_runtime_table_create(
        "generation_batches",
        {"id", "status", "created_at"},
        {"id", "status"},
    ) is False


def test_unknown_table_is_never_skipped() -> None:
    assert should_skip_existing_runtime_table_create(
        "users", {"id"}, {"id"}
    ) is False


def test_existing_runtime_index_name_can_be_kept_without_dropping_it() -> None:
    assert should_skip_existing_runtime_index_create(
        "ix_option_contracts_underlying_symbol",
        "option_contracts",
        {"ix_option_contracts_underlying_symbol"},
    ) is True


def test_unknown_index_is_never_skipped() -> None:
    assert should_skip_existing_runtime_index_create(
        "ix_users_email", "users", {"ix_users_email"}
    ) is False
