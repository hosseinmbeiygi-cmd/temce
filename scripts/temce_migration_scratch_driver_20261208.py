"""Test-only scratch migration driver. No launcher, connector, CLI, or cleanup."""
from __future__ import annotations

import hmac
import re
import runpy
import stat
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
# Importing the scripts package initializes legacy environment settings. Load only the file.
GATE = SimpleNamespace(**runpy.run_path(str(ROOT / "scripts" / "temce_migration_scratch_gate_20261208.py")))
BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
BIN_HASH = {
    "initdb.exe": "7489222c95d6cf48e110896f74a32572487bd23b7c7398eac33bdd05d06d0956",
    "postgres.exe": "ed1fa062cea44b0d200d2e10099ebc85faff7ef27df75a2e813ffd56d8a60868",
}
VERSION = "SELECT version_num FROM public.alembic_version"
SQL_IDENTITY = """
SELECT host(inet_server_addr()) AS host, inet_server_port() AS port,
       current_setting('data_directory') AS data_dir, current_database() AS database,
       session_user AS session_role, current_user AS effective_role,
       current_setting('server_version_num')::int AS version_num,
       (pg_control_system()).system_identifier::text AS system_identifier,
       (SELECT nonce FROM temce_scratch_control.instance WHERE singleton) AS nonce,
       to_regclass('public.alembic_version') IS NOT NULL AS has_version
"""
ZONES = ("UTC", "Asia/Tehran")
RELATIONS = {"vw_fund_symbols": "v", "mv_latest_brsapi_symbol_snapshot": "m"}


class ScratchError(RuntimeError):
    """Fixed message safe to report without a credential or provider SQL error."""



SCRATCH_DRIVER = "postgresql+psycopg2"
SCRATCH_PSYCOPG2_VERSION = "2.9.12"


def pinned_dbapi():
    """Only the reviewed, locally present synchronous driver; never connect."""
    try:
        import psycopg2
    except ImportError:
        raise ScratchError("pinned scratch psycopg2 driver unavailable") from None
    if psycopg2.__version__.partition(" ")[0] != SCRATCH_PSYCOPG2_VERSION:
        raise ScratchError("scratch psycopg2 version mismatch")
    return psycopg2


def _raw_checkout(conn, target, approval):
    """Check SQLAlchemy's URL, built-in dialect/pool and the actual DBAPI checkout."""
    from sqlalchemy import Connection
    from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2
    from sqlalchemy.pool import NullPool

    module = pinned_dbapi()
    if not isinstance(conn, Connection) or conn.closed or conn.invalidated or not conn.in_transaction():
        raise ScratchError("scratch connection unavailable")
    url = conn.engine.url
    dialect = conn.dialect
    if ((url.drivername, url.host, url.port, url.database, url.username)
            != (SCRATCH_DRIVER, target.host, target.port, target.database, target.role)
            or url.query or not isinstance(url.password, str)
            or not hmac.compare_digest(url.password, approval.password)
            or type(dialect) is not PGDialect_psycopg2 or dialect is not conn.engine.dialect
            or dialect.driver != "psycopg2" or dialect.is_async or dialect.dbapi is not module
            or type(conn.engine.pool) is not NullPool):
        raise ScratchError("scratch connection options do not exactly match")
    raw = conn.connection.driver_connection
    if type(raw) is not module.extensions.connection or raw.closed != 0 or raw.autocommit is not False:
        raise ScratchError("scratch DBAPI connection is not the pinned transactional checkout")
    dsn = raw.get_dsn_parameters()
    if ((dsn.get("host"), dsn.get("port"), dsn.get("dbname"), dsn.get("user"))
            != (target.host, str(target.port), target.database, target.role)
            or dsn.get("hostaddr") not in (None, "", target.host)
            or dsn.get("service") or dsn.get("options")):
        raise ScratchError("actual scratch DBAPI connection settings differ")
    return raw

def _exe(name: str) -> Path:
    if name not in BIN_HASH:
        raise ScratchError("scratch executable not approved")
    GATE._safe_existing_dir(BIN)
    path = BIN / name
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_file_attributes & 0x400
                or sha256(path.read_bytes()).hexdigest() != BIN_HASH[name]):
            raise ScratchError("scratch executable identity changed")
    except (OSError, AttributeError):
        raise ScratchError("scratch executable identity unavailable") from None
    return path


def native_plan(target, approval, *, phase: str) -> tuple[Path | str, ...]:
    """Read-only Windows commands. Intentionally cannot launch either executable."""
    GATE.validate_target(target, approval)
    if phase == "init":
        # initdb must never touch an existing data directory with contents.
        if any(target.data_dir.iterdir()):
            raise ScratchError("scratch initialization requires an empty directory")
        return (_exe("initdb.exe"), "-D", str(target.data_dir), "--username", "bootstrap_" + approval.instance,
                "--auth-host=scram-sha-256", "--auth-local=scram-sha-256", "--pwprompt", "--encoding=UTF8")
    if phase == "start":
        marker = target.data_dir / "PG_VERSION"
        if not marker.is_file() or marker.is_symlink() or marker.read_bytes() != b"18\n":
            raise ScratchError("scratch directory is not an initialized PostgreSQL 18 directory")
        if any(p.name == "postmaster.pid" for p in target.data_dir.iterdir()):
            raise ScratchError("scratch directory already has a process marker")
        # A freshly initialized directory plus an independent bootstrap receipt is required by the supervisor.
        return (_exe("postgres.exe"), "-D", str(target.data_dir),
                "-h", GATE.HOST, "-p", str(GATE.PORT), "-c", "log_statement=none",
                "-c", "log_connections=off", "-c", "log_disconnections=off",
                "-c", "max_connections=8", "-c", "shared_buffers=32MB",
                "-c", "unix_socket_directories=")
    raise ScratchError("unsupported scratch process phase")


@dataclass(frozen=True, repr=False)
class ProcessProof:
    """Inputs from independently collected OS/start receipts; never just a PID file."""
    pid: int
    created_ns: int
    executable: Path
    data_dir: Path
    host: str
    port: int
    system_identifier: str = field(repr=False)
    nonce: str = field(repr=False)
    retained_handle: object = field(repr=False)


def verify_process(target, approval, started: ProcessProof, observed: ProcessProof) -> None:
    """Validation only. A PID-based stop command is deliberately not provided."""
    GATE.validate_target(target, approval)
    if (not isinstance(started, ProcessProof) or not isinstance(observed, ProcessProof)
            or type(started.pid) is not int or started.pid <= 4 or started.created_ns <= 0
            or started.retained_handle is None or observed.retained_handle is not started.retained_handle
            or started.executable != _exe("postgres.exe")
            or (started.data_dir, started.host, started.port) != (target.data_dir, target.host, target.port)
            or not re.fullmatch("[1-9][0-9]{0,19}", started.system_identifier)
            or not hmac.compare_digest(started.nonce, approval.nonce)
            or started != observed):
        raise ScratchError("scratch child process identity mismatch")


def _revision(conn) -> str:
    from sqlalchemy import text

    rows = conn.execute(text(VERSION)).scalars().all()
    if len(rows) != 1 or not isinstance(rows[0], str):
        raise ScratchError("scratch requires exactly one migration head")
    return rows[0]


def closure_fingerprint() -> str:
    # Compute read-only input bytes; a trusted operator supplies the independently pinned value.
    base = ROOT / "migrations"
    parts = sorted((*base.glob("*.py"), *base.joinpath("versions").glob("*.py")))
    h = sha256()
    for path in parts:
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ScratchError("migration closure contains a link or reparse point")
        h.update(path.relative_to(base).as_posix().encode("utf-8") + b"\0")
        h.update(sha256(path.read_bytes()).digest())
    return h.hexdigest()


class StepDriver:
    """Caller supplies a scratch-only, already-open connection and owns its transaction.

    No credentials are accepted from the environment. The independently observed
    process proof must be refreshed by the caller before every step.
    """

    def __init__(self, target, approval, started: ProcessProof, *, approved_closure_sha256: str):
        self._approved_closure = approved_closure_sha256
        self._target = target
        self._approval = approval
        self._started = started
        self._next = 0
        self._failed = False

    def step(self, conn, observed: ProcessProof, *, check=None) -> tuple[str, str]:
        if self._failed:
            raise ScratchError("scratch driver halted after failure; no retry on the same instance")
        self._failed = True
        try:
            result = self._step(conn, observed, check)
        except Exception:
            # Treat provider, driver, and callback exceptions as potentially secret.
            raise ScratchError("scratch step failed; do not commit or reuse the instance") from None
        self._failed = False
        self._next += 1
        return result

    def _step(self, conn, observed: ProcessProof, check) -> tuple[str, str]:
        from alembic import command
        from alembic.config import Config
        from sqlalchemy import text

        target, approval = self._target, self._approval
        if not isinstance(self._approved_closure, str) or not hmac.compare_digest(
            self._approved_closure, closure_fingerprint()
        ):
            raise ScratchError("migration closure fingerprint does not match approval")
        GATE.matrix_plan(ROOT)
        verify_process(target, approval, self._started, observed)
        raw_connection = _raw_checkout(conn, target, approval)
        operation, revision = GATE.MATRIX[approval.suite][0][self._next]

        def attest(supplied):
            if supplied is not conn or _raw_checkout(supplied, target, approval) is not raw_connection:
                raise ScratchError("different physical scratch connection supplied")
            row = supplied.execute(text(SQL_IDENTITY)).mappings().one()
            if not 180000 <= row["version_num"] < 190000:
                raise ScratchError("incorrect scratch PostgreSQL major")
            identity = GATE.SqlIdentity(row["host"], row["port"], Path(row["data_dir"]), row["database"],
                                        row["session_role"], row["effective_role"], row["nonce"],
                                        row["system_identifier"], _revision(supplied) if row["has_version"] else None)
            GATE.validate_step(target, approval, suite=approval.suite, step=self._next, operation=operation,
                               revision=revision, sql_identity=identity,
                               expected_system_identifier=self._started.system_identifier)
            # Bound this transaction without trusting server or environment defaults.
            supplied.execute(text("SET LOCAL lock_timeout = '3s'"))
            supplied.execute(text("SET LOCAL statement_timeout = '90s'"))
            return supplied

        config = Config(attributes={"temce_verified_scratch": True, "connection": conn,
                                    "temce_attest_scratch_connection": attest})
        config.set_main_option("script_location", str(ROOT / "migrations"))
        if operation == "upgrade":
            command.upgrade(config, revision)
        elif operation == "downgrade":
            command.downgrade(config, revision)
        else:
            raise ScratchError("unapproved mutation")
        if _raw_checkout(conn, target, approval) is not raw_connection or _revision(conn) != revision:
            raise ScratchError("scratch revision did not match exact target")
        if approval.suite in {"stamp", "sector"}:
            fixture_check(conn, approval.suite, self._next)
        if check is not None:
            check(conn, approval.suite, self._next)
        return operation, revision


def assert_stamp_rows(rows_by_zone, expected: tuple[Decimal | None, ...], *,
                      upgraded: bool) -> None:
    """Compare numeric epoch and wall offset; require all four seeded precision cases."""
    if len(expected) != 4 or sum(value is None for value in expected) != 1:
        raise ScratchError("exact four timestamp fixtures required")
    micros = {int((value % 1) * 1_000_000) for value in expected if type(value) is Decimal}
    if micros != {0, 1, 123456} or set(rows_by_zone) != set(ZONES):
        raise ScratchError("required exact timestamp precision or timezone missing")
    for zone in ZONES:
        rows = rows_by_zone[zone]
        if len(rows) != 4:
            raise ScratchError("timestamp row count changed")
        for (kind, epoch, aware), wanted in zip(rows, expected, strict=True):
            expected_type = "timestamp with time zone" if upgraded else "character varying"
            if kind != expected_type or epoch != wanted or (epoch is not None and type(epoch) is not Decimal):
                raise ScratchError("timestamp precision, type or instant changed")
            if wanted is None:
                if aware is not None:
                    raise ScratchError("NULL timestamp changed")
            elif not upgraded:
                if aware != STAMP_VALUES[expected.index(wanted)]:
                    raise ScratchError("timestamp UTC text round trip changed")
            elif not hasattr(aware, "utcoffset") or aware.utcoffset() is None:
                raise ScratchError("timestamp timezone semantics changed")
            else:
                instant = aware.astimezone(ZoneInfo(zone))
                if instant.utcoffset() != aware.utcoffset():
                    raise ScratchError("timestamp did not use the selected session timezone")


def assert_sector_rows(rows, *, upgraded: bool) -> None:
    values = (None, 0, 51, -2147483648, 2147483647)
    expected = values if upgraded else tuple(None if value is None else str(value) for value in values)
    if len(rows) != len(values):
        raise ScratchError("sector fixture row count changed")
    for (kind, actual), wanted in zip(rows, expected, strict=True):
        expected_type = "integer" if upgraded else "character varying"
        if kind != expected_type or actual != wanted or type(actual) is not type(wanted):
            raise ScratchError("sector value or type did not round trip")


def assert_view_snapshots(before, after, *, column: str, sql_type: str) -> None:
    """Compare exact structural/runtime receipts, allowing only the target column type."""
    if set(before) != set(RELATIONS) or set(after) != set(RELATIONS):
        raise ScratchError("both owned dependent views must be checked")
    keys = {"kind", "definition", "rows", "indexes", "acl", "populated", "types", "comment"}
    for view, relkind in RELATIONS.items():
        old, new = before[view], after[view]
        if not keys.issubset(old) or not keys.issubset(new) or new["kind"] != relkind or not isinstance(new["rows"], int) or new["rows"] <= 0:
            raise ScratchError("incomplete or empty dependent view proof")
        if not new["populated"] or any(old[key] != new[key] for key in keys - {"types"}):
            raise ScratchError("dependent view contract drift")
        expected_types = dict(old["types"])
        if column in expected_types:
            expected_types[column] = sql_type
        if new["types"] != expected_types:
            raise ScratchError("dependent view column type mismatch")



STAMP_VALUES = (None, "2026-06-05 00:00:00", "2026-06-05 00:00:00.000001", "2026-06-05 00:00:00.123456")
STAMP_EXPECTED = (None, Decimal("1780617600"), Decimal("1780617600.000001"), Decimal("1780617600.123456"))
SECTOR_VALUES = (None, "0", "51", "-2147483648", "2147483647")


def fixture_check(conn, suite: str, step: int) -> None:
    """Test callback on the attested scratch transaction only.

    At the predecessor, verify the expected legacy schema before inserting
    fixture-only rows (no replace/delete). Every next step reads the same IDs.
    Canonical view contracts beyond row counts use assert_view_snapshots.
    """
    from sqlalchemy import text

    if suite not in {"stamp", "sector"}:
        raise ScratchError("historical fixture is not the fresh-to-head check")
    upgraded = step in {1, 3}
    column = "fetched_at" if suite == "stamp" else "sector_id"
    if upgraded:
        expected = "timestamp with time zone" if suite == "stamp" else "integer"
    else:
        expected = "character varying(30)" if suite == "stamp" else "character varying(20)"
    kind = conn.execute(text(
        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
        "WHERE attrelid = 'public.brsapi_symbol_snapshots'::regclass AND attname = :column"
    ), {"column": column}).scalar_one()
    if kind != expected:
        raise ScratchError("historical fixture column differs from the exact expected type")
    if step == 0:
        count = conn.execute(text("SELECT count(*) FROM public.brsapi_symbol_snapshots")).scalar_one()
        if count != 0:
            raise ScratchError("historical fixture requires an empty dedicated table")
        if suite == "stamp":
            params = [{"symbol": f"TEMCE-FIX-{i}", "id": f"TEMCE-INS-{i}", "value": value}
                      for i, value in enumerate(STAMP_VALUES)]
            conn.execute(text(
                "INSERT INTO public.brsapi_symbol_snapshots (ins_id,symbol,price_last,fetched_at) "
                "VALUES (:id,:symbol,1000,:value)"
            ), params)
        else:
            params = [{"symbol": f"TEMCE-FIX-{i}", "id": f"TEMCE-INS-{i}", "value": value}
                      for i, value in enumerate(SECTOR_VALUES)]
            conn.execute(text(
                "INSERT INTO public.brsapi_symbol_snapshots (ins_id,symbol,price_last,fetched_at,sector_id) "
                "VALUES (:id,:symbol,1000,'2026-06-05 00:00:00+00',:value)"
            ), params)
    if suite == "stamp":
        epoch_expr = ("fetched_at" if upgraded else "CAST(fetched_at AS timestamp) AT TIME ZONE 'UTC'")
        rows_by_zone = {}
        for zone in ZONES:
            conn.execute(text("SELECT set_config('TimeZone', :zone, true)"), {"zone": zone})
            rows_by_zone[zone] = conn.execute(text(
                f"SELECT pg_typeof(fetched_at)::text, extract(epoch FROM ({epoch_expr})), fetched_at "
                "FROM public.brsapi_symbol_snapshots WHERE symbol LIKE 'TEMCE-FIX-%' ORDER BY symbol"
            )).all()
        assert_stamp_rows(rows_by_zone, STAMP_EXPECTED, upgraded=upgraded)
    else:
        rows = conn.execute(text(
            "SELECT pg_typeof(sector_id)::text, sector_id FROM public.brsapi_symbol_snapshots "
            "WHERE symbol LIKE 'TEMCE-FIX-%' ORDER BY symbol"
        )).all()
        assert_sector_rows(rows, upgraded=upgraded)


def capture_views(conn) -> dict:
    """Read metadata and counts only for the two checked, fixed public relations."""
    from sqlalchemy import text

    result = {}
    for name in RELATIONS:
        qualified = "public." + name
        row = conn.execute(text(
            "SELECT relkind, pg_get_viewdef(oid, false) AS definition, relispopulated AS populated, "
            "COALESCE(relacl::text,'') AS acl, obj_description(oid) AS comment "
            "FROM pg_class WHERE oid = CAST(:qualified AS regclass)"
        ), {"qualified": qualified}).mappings().one()
        indexes = conn.execute(text(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' AND tablename=:name ORDER BY indexname"
        ), {"name": name}).scalars().all()
        types = conn.execute(text(
            "SELECT attname, format_type(atttypid,atttypmod) FROM pg_attribute "
            "WHERE attrelid=CAST(:qualified AS regclass) AND attnum>0 AND NOT attisdropped ORDER BY attnum"
        ), {"qualified": qualified}).all()
        populated = row["populated"] if row["relkind"] == "m" else True
        count = conn.execute(text(f"SELECT count(*) FROM {qualified}")).scalar_one() if populated else None
        result[name] = {"kind": row["relkind"], "definition": row["definition"],
                        "populated": populated, "rows": count, "acl": row["acl"],
                        "comment": row["comment"], "indexes": tuple(indexes), "types": dict(types)}
    return result
