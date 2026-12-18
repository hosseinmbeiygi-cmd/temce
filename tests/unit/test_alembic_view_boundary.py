"""Tests for the explicit view/table boundary in Alembic autogenerate."""

from migrations.metadata_filters import (
    should_ignore_reflected_only_object,
    should_ignore_view_backed_table,
)


def test_only_known_view_relations_are_ignored_from_table_creation_diff() -> None:
    assert should_ignore_view_backed_table("daily_history", "v") is True
    assert should_ignore_view_backed_table("intraday_trades", "v") is True
    assert should_ignore_view_backed_table("symbol_relations", "v") is False
    assert should_ignore_view_backed_table("daily_history", "r") is False
    assert should_ignore_view_backed_table("unknown", "v") is False


def test_existing_objects_outside_target_metadata_are_never_proposed_for_deletion() -> None:
    assert should_ignore_reflected_only_object(
        object_type="table", reflected=True, compare_to=None
    ) is True
    assert should_ignore_reflected_only_object(
        object_type="column", reflected=True, compare_to=None
    ) is True
    assert should_ignore_reflected_only_object(
        object_type="index", reflected=True, compare_to=None
    ) is True


def test_target_additions_and_matched_objects_remain_visible_to_autogenerate() -> None:
    assert should_ignore_reflected_only_object(
        object_type="table", reflected=False, compare_to=None
    ) is False
    assert should_ignore_reflected_only_object(
        object_type="column", reflected=True, compare_to=object()
    ) is False
