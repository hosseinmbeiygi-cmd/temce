"""Offline TEMCE migration rehearsal planning gate. No DB/network/process entrypoint."""
from __future__ import annotations

import argparse
import hmac
import json
import re
import secrets
import stat
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

HOST, PORT = "127.0.0.1", 55873
SCRATCH_BASE = Path(r"C:\Users\Iran\AppData\Local\TEMCE\MigrationScratch")
HEAD = "0195_alert_null_scope_uniqueness"
PINS = {
    "0132_repair_ingestion_tables": "39dd0805a6bf586b1b816b0fd1dcec362fb3afceb435aba5cd6414d662659cca",
    "0133_brsapi_snapshot_fetched_at_timestamptz": "ab0ba84238a44ae150591ed94dc03f150474aa6a6d2d5606fb0f43342a4c59a7",
    "0138_quote_trade_quality_constraints": "7e66076df30b1be51fffc91325e3f1fd3a224aaf6768de0ec1f9d2c77262b20c",
    "0139_brsapi_snapshot_sector_id_integer": "37d948ff79231f308a4d0600a9acf67535f330319c38b8a7e6710effc31779fa",
    "0194_instrument_scope_columns": "c418f1d6633df20f0b0681bffb427fab5e7a590e1595064ea9030b8bbf99ea62",
    HEAD: "a4ad7e3b55cdca74c4a22d0f40b6c185af4d28f88ab7c1fc673eb9115b7b251d",
}
FRESH = (("upgrade", HEAD), ("downgrade", "0194_instrument_scope_columns"), ("upgrade", HEAD))
# Alembic IDs are short for these historical revisions; the hash keys are file stems.
STAMP = ("0132", "0133")
SECTOR = ("0138", "0139")
MATRIX = {
    "fresh": (FRESH, ("fresh isolated Timescale DB; verify head, readiness, downgrade one, restore head",)),
    "stamp": (
        (("upgrade", STAMP[0]), ("upgrade", STAMP[1]), ("downgrade", STAMP[0]), ("upgrade", STAMP[1])),
        ("seed NULL, whole seconds, .123456 and .000001 before first 0133"
         "; exact UTC numeric epoch and read/write across UTC and Asia/Tehran",
         "compare both dependent views after each step: types, rows, indexes, ACL and population"),
    ),
    "sector": (
        (("upgrade", SECTOR[0]), ("upgrade", SECTOR[1]), ("downgrade", SECTOR[0]), ("upgrade", SECTOR[1])),
        ("seed NULL, 0 and signed int4 boundaries; malformed, fractional and overflow fail atomically",
         "real parser/sync/repository/query/API JSON; loaded market breadth and MV refresh"),
    ),
}


class GateError(ValueError):
    """Fixed, non-secret diagnostic."""


@dataclass(frozen=True, repr=False)
class Approval:
    instance: str
    suite: str
    nonce: str = field(repr=False)
    password: str = field(repr=False)


@dataclass(frozen=True, repr=False)
class Target:
    host: str
    port: int
    data_dir: Path
    database: str
    role: str
    nonce: str = field(repr=False)


@dataclass(frozen=True, repr=False)
class SqlIdentity:
    """Expected fields from the same live session, never SQL text or CLI arguments."""
    host: str
    port: int
    data_dir: Path
    database: str
    session_role: str
    effective_role: str
    protected_nonce: str = field(repr=False)
    # PostgreSQL system_identifier and bootstrap attestation pin the actual instance.
    system_identifier: str = field(repr=False)
    current_revision: str | None = None


def new_approval(*, suite: str, owner_approval: bool = False) -> Approval:
    # A local caller must bind this explicit signal to independently obtained owner approval.
    if owner_approval is not True:
        raise GateError("explicit scratch approval required")
    if suite not in MATRIX:
        raise GateError("unknown scratch suite")
    return Approval(secrets.token_hex(8), suite, secrets.token_hex(32), secrets.token_urlsafe(32))


def _safe_existing_dir(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise GateError("unsafe scratch path")
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except OSError:
            raise GateError("scratch directory does not exist or is inaccessible") from None
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise GateError("scratch path contains a link, reparse point or non-directory")


def validate_target(target: Target, approval: Approval, *, scratch_base: Path = SCRATCH_BASE) -> None:
    if target.host != HOST or type(target.port) is not int or target.port != PORT:
        raise GateError("scratch endpoint not allowed")
    if not isinstance(approval.instance, str) or not re.fullmatch("[a-f0-9]{16}", approval.instance):
        raise GateError("missing scratch instance identity")
    if not (isinstance(target.nonce, str) and isinstance(approval.nonce, str)
            and re.fullmatch("[a-f0-9]{64}", approval.nonce)
            and re.fullmatch("[a-f0-9]{64}", target.nonce)
            and hmac.compare_digest(target.nonce, approval.nonce)):
        raise GateError("missing or incorrect scratch nonce")
    if not isinstance(approval.password, str) or not re.fullmatch("[A-Za-z0-9_-]{43}", approval.password):
        raise GateError("missing instance credential")
    if target.database != "temce_scratch_" + approval.instance or target.role != "scratch_" + approval.instance:
        raise GateError("target is not a dedicated scratch database and role")
    if target.data_dir != scratch_base / approval.instance / "pgdata":
        raise GateError("scratch path not allowed")
    _safe_existing_dir(target.data_dir)


def validate_step(
    target: Target,
    approval: Approval,
    *,
    suite: str,
    step: int,
    operation: str,
    revision: str,
    sql_identity: SqlIdentity,
    expected_system_identifier: str,
    scratch_base: Path = SCRATCH_BASE,
) -> None:
    """Validate evidence only; does not permit or dispatch Alembic from this program."""
    validate_target(target, approval, scratch_base=scratch_base)
    if (suite != approval.suite or suite not in MATRIX or type(step) is not int or step < 0
            or step >= len(MATRIX[suite][0]) or MATRIX[suite][0][step] != (operation, revision)):
        raise GateError("unsafe or out-of-sequence migration operation")
    if not isinstance(sql_identity, SqlIdentity):
        raise GateError("missing SQL session identity")
    expected_current = MATRIX[suite][0][step - 1][1] if step > 0 else None
    if (sql_identity.current_revision != expected_current
            or type(sql_identity.port) is not int
            or not isinstance(expected_system_identifier, str)
            or not re.fullmatch("[1-9][0-9]{0,19}", expected_system_identifier)
            or sql_identity.system_identifier != expected_system_identifier
            or (sql_identity.host, sql_identity.port, sql_identity.data_dir, sql_identity.database,
                sql_identity.session_role, sql_identity.effective_role)
            != (target.host, target.port, target.data_dir, target.database, target.role, target.role)
            or not isinstance(sql_identity.protected_nonce, str)
            or not re.fullmatch("[a-f0-9]{64}", sql_identity.protected_nonce)
            or not hmac.compare_digest(sql_identity.protected_nonce, approval.nonce)):
        raise GateError("SQL scratch identity mismatch")


def matrix_plan(root: Path) -> dict:
    # No repo or configuration imports, no .env discovery and no shell command output.
    for revision, digest in PINS.items():
        path = root / "migrations" / "versions" / (revision + ".py")
        try:
            if sha256(path.read_bytes()).hexdigest() != digest:
                raise GateError("migration input differs from pinned bytes")
        except OSError:
            raise GateError("pinned migration input unavailable") from None
    return {"execution": "disabled", "db_connected": False, "head_pinned": HEAD, "revision_sha256": PINS,
            "matrix": {name: {"steps": steps, "assertions": assertions}
                       for name, (steps, assertions) in MATRIX.items()}}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        del message
        self.exit(2, "Only the offline plan command is accepted.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("command", choices=("plan",))
    parser.parse_args(argv)
    try:
        print(json.dumps(matrix_plan(Path(__file__).resolve().parents[1]), indent=2))
        return 0
    except GateError as err:
        print(str(err))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

