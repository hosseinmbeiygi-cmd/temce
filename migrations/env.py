from __future__ import annotations

import asyncio
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import Connection, create_engine, pool, text
from sqlalchemy.ext.asyncio import create_async_engine

# Add project root to sys.path so imports like 'from core.config import settings' work
# when Alembic runs migrations from the project root.
_project_root = str(Path(__file__).resolve().parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from migrations.metadata_filters import (
    VIEW_BACKED_TABLES,
    should_ignore_reflected_only_object,
    should_ignore_view_backed_table,
)
from migrations.target_metadata import TARGET_METADATA

config = context.config

target_metadata = TARGET_METADATA


def _existing_relation_kind(name: str) -> str | None:
    """Inspect only the known view boundary during online autogenerate."""

    if name not in VIEW_BACKED_TABLES or context.is_offline_mode():
        return None
    bind = context.get_bind()
    if bind is None:
        return None
    return bind.execute(
        text(
            "SELECT c.relkind::text "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relname = :name"
        ),
        {"name": name},
    ).scalar_one_or_none()


def _alembic_command_name() -> str | None:
    """Return the CLI command without assuming Alembic's argparse shape."""
    options = getattr(config, "cmd_opts", None)
    value = getattr(options, "cmd", None) or getattr(options, "command", None)
    name = getattr(value, "__name__", value)
    return name if isinstance(name, str) else None


def _should_mutate_version_table() -> bool:
    """Keep read-only Alembic commands free of compatibility DDL."""
    return _alembic_command_name() not in {
        "check",
        "current",
        "history",
        "heads",
        "show",
        "branches",
        "revision",
    }


def include_object(object_, name: str, type_, reflected: bool, compare_to) -> bool:
    """Keep live-only objects out of destructive autogenerate diffs.

    Existing tables/columns/indexes absent from current metadata are retained
    for explicit review instead of being emitted as drop operations. This is
    a safety boundary for the mixed legacy/current schema; additive and matched
    changes still reach Alembic's normal comparison logic.
    """

    if should_ignore_reflected_only_object(
        object_type=type_, reflected=reflected, compare_to=compare_to
    ):
        return False

    if type_ == "table" and not reflected and compare_to is None:
        return not should_ignore_view_backed_table(name, _existing_relation_kind(name))
    return True


def run_migrations_offline() -> None:
    from core.config import settings

    url = settings.database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    # A few legacy revisions probe information_schema through op.get_bind(),
    # which is None during ordinary Alembic --sql rendering.  Keep the normal
    # path unchanged; this explicit opt-in is only a schema-only renderer for
    # reviewing a known revision range and must never be used online.
    x_args = context.get_x_argument(as_dictionary=True)
    if x_args.get("schema_only") == "1":
        from migrations.offline_schema_probe import (
            OfflineSchemaProbe,
            install_schema_only_execute_compat,
            install_schema_only_inspection_compat,
        )

        context.get_context().impl.connection = OfflineSchemaProbe()
        install_schema_only_execute_compat()
        install_schema_only_inspection_compat()
        context.static_output(
            "-- WARNING: schema-only offline rendering; probe results are assumed empty. "
            "Do not execute this SQL without an isolated migration review."
        )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):
    # Alembic's default version_num is VARCHAR(32); several revision ids in this
    # chain are longer (e.g. 0030_symbol_snapshot_dashboard_index = 35 chars).
    # Ensure/widen the version column before Alembic writes to it (DB-02, 2026-10-30).
    from migrations.alembic_compat import (
        ensure_alembic_version_width,
        install_existing_runtime_column_add_compat,
        install_existing_runtime_index_create_compat,
        install_existing_runtime_table_create_compat,
    )

    if _should_mutate_version_table():
        ensure_alembic_version_width(connection)
    # Revisions 0141 and earlier include legacy ``op.execute(text, params)``
    # calls. Keep the revision files immutable and adapt that call form only
    # while Alembic is running migrations; application SQL is unaffected.
    from migrations.offline_schema_probe import install_legacy_execute_compat

    install_existing_runtime_table_create_compat()
    install_existing_runtime_index_create_compat()
    install_existing_runtime_column_add_compat()
    install_legacy_execute_compat()
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    from core.config import settings

    connectable = create_async_engine(settings.database_url_async, poolclass=pool.NullPool)
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
        # SQLAlchemy 2.0 rolls back an implicit transaction on close; Alembic's
        # begin_transaction() is a no-op when one is already open, so commit here
        # or the whole upgrade is discarded (DB-02, 2026-10-30).
        await connection.commit()
    await connectable.dispose()


def run_migrations_online() -> None:
    from core.config import settings

    # SQLite path: retained for offline SQL generation and local Alembic
    # autogenerate tests ONLY. init_database() rejects SQLite at runtime,
    # so this branch never runs in production or staging (DB-09).
    if settings.database_url.startswith("sqlite"):
        connectable = create_engine(settings.database_url, poolclass=pool.NullPool)
        with connectable.connect() as connection:
            do_run_migrations(connection)
            connection.commit()
    else:
        asyncio.run(run_async_migrations())


_SCRATCH_MODE = "temce_verified_scratch"
_SCRATCH_ATTEST = "temce_attest_scratch_connection"


def _run_verified_scratch() -> None:
    """Run on one caller-owned transaction after its trusted same-session attestation.

    The Python-only callback must read SQL identity on the connection it gets,
    validate it with the scratch gate against independently pinned inputs, and
    return that exact connection. This hook does not bootstrap or attest a server.
    """
    attributes = config.attributes
    connection = attributes.get("connection")
    attest = attributes.get(_SCRATCH_ATTEST)
    if attributes.get(_SCRATCH_MODE) is not True or context.is_offline_mode():
        raise RuntimeError("explicit online scratch mode required")
    if (not isinstance(connection, Connection) or not callable(attest)
            or connection.closed or connection.invalidated
            or connection.dialect.name != "postgresql" or connection.dialect.is_async
            or not connection.in_transaction()):
        raise RuntimeError("scratch mode requires an attester and active synchronous PostgreSQL transaction")

    transaction = connection.get_transaction()
    checkout = connection.connection
    driver = checkout.driver_connection
    if transaction is None or driver is None:
        raise RuntimeError("scratch transaction or driver connection unavailable")

    def same_session() -> bool:
        return (
            not connection.closed
            and not connection.invalidated
            and connection.in_transaction()
            and connection.get_transaction() is transaction
            and connection.connection is checkout
            and checkout.driver_connection is driver
        )

    try:
        attested = attest(connection)
        unchanged = same_session()
    except Exception:
        raise RuntimeError("scratch connection attestation failed") from None
    if attested is not connection or not unchanged:
        raise RuntimeError("scratch connection or transaction changed during attestation")

    do_run_migrations(connection)
    if not same_session():
        raise RuntimeError("scratch connection or transaction changed during migration")
    # Never commit, close, roll back, or dispose a caller-owned connection here.


attributes = config.attributes
if any(key in attributes for key in (_SCRATCH_MODE, _SCRATCH_ATTEST, "connection")):
    _run_verified_scratch()
else:
    if config.config_file_name is not None:
        fileConfig(config.config_file_name)
    if context.is_offline_mode():
        run_migrations_offline()
    else:
        run_migrations_online()
