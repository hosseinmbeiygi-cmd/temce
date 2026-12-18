"""Explicit metadata boundaries for Alembic autogenerate."""

from __future__ import annotations

VIEW_BACKED_TABLES = frozenset({"daily_history", "intraday_trades"})

_DESTRUCTIVE_REFLECTION_TYPES = frozenset(
    {
        "table",
        "column",
        "index",
        "unique_constraint",
        "foreign_key_constraint",
        "primary_key_constraint",
        "check_constraint",
    }
)


def should_ignore_view_backed_table(name: str, relation_kind: str | None) -> bool:
    """Ignore only ORM names backed by an existing PostgreSQL view."""

    return name in VIEW_BACKED_TABLES and relation_kind == "v"


def should_ignore_reflected_only_object(
    *, object_type: str, reflected: bool, compare_to: object | None
) -> bool:
    """Prevent autogenerate from proposing destructive removal of live objects.

    A reflected object with no metadata counterpart is an object that exists in
    the database but is absent from the current ORM target. In this repository
    that state is expected for legacy, operational, and user-created tables;
    treating it as a deletion candidate is unsafe. Additions and matched
    objects remain visible to Alembic so this guard does not turn into a broad
    drift suppressor.
    """

    return (
        object_type in _DESTRUCTIVE_REFLECTION_TYPES
        and reflected
        and compare_to is None
    )
