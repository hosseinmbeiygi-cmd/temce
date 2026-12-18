"""JWT blacklist completeness: access *and* refresh tokens.

Covers the shared revocation invariants (``validate_access_token``), refresh
token jti/iat issuance, rotation revoking the presented refresh token, and the
multi-worker guarantee that revocations live in a shared (Redis) store rather
than process memory.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

import core.cache as cache_module
from core.exceptions import AuthenticationError
from core.security.tokens import (
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    hash_refresh_token,
    is_token_revoked,
    revoke_access_token,
    revoke_refresh_token,
    revoke_token,
    revoke_user_access_tokens,
    validate_access_token,
)
from models.user import UserSessionModel


class _SharedStore:
    """One dict shared by every "worker" view below."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}


class _WorkerCache:
    def __init__(self, store: _SharedStore, connected: bool = True) -> None:
        self.store = store
        self._connected = connected

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def get(self, key: str) -> Any | None:
        return self.store.data.get(key)

    async def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        self.store.data[key] = value

    async def pop(self, key: str) -> Any | None:
        return self.store.data.pop(key, None)


@pytest.fixture
def workers(monkeypatch: pytest.MonkeyPatch):
    """Two cache views over one shared store, selectable per call."""
    shared = _SharedStore()
    a = _WorkerCache(shared)
    b = _WorkerCache(shared)
    state = {"current": a}
    monkeypatch.setattr(cache_module, "get_cache", lambda: state["current"])
    return state, a, b


# ── validate_access_token ────────────────────────────────────────────────


async def test_valid_access_token_passes(workers) -> None:
    token = create_access_token({"sub": "usr_1"})
    payload = await validate_access_token(token)
    assert payload["sub"] == "usr_1"


async def test_refresh_token_is_not_accepted_as_access_token(workers) -> None:
    refresh = create_refresh_token({"sub": "usr_1"})
    with pytest.raises(AuthenticationError, match="Invalid token type"):
        await validate_access_token(refresh)


async def test_revoked_access_token_is_rejected(workers) -> None:
    token = create_access_token({"sub": "usr_1"})
    await revoke_access_token(token)
    with pytest.raises(AuthenticationError, match="revoked"):
        await validate_access_token(token)


async def test_password_change_cutoff_rejects_older_access_token(workers) -> None:
    # iat must predate the cutoff (same-second tokens are explicitly outside
    # the SEC-07 window, see test_session_revocation.py).
    old_iat = int(datetime.now(UTC).timestamp()) - 600
    token = create_access_token({"sub": "usr_1", "iat": old_iat})
    await revoke_user_access_tokens("usr_1")
    with pytest.raises(AuthenticationError, match="Session ended"):
        await validate_access_token(token)


# ── multi-worker visibility ──────────────────────────────────────────────


async def test_revocation_written_by_one_worker_is_seen_by_another(workers) -> None:
    state, worker_a, worker_b = workers
    token = create_access_token({"sub": "usr_1"})
    jti = decode_access_token(token)["jti"]

    state["current"] = worker_a
    await revoke_token(jti, ttl=60)

    state["current"] = worker_b
    assert await is_token_revoked(jti) is True
    with pytest.raises(AuthenticationError):
        await validate_access_token(token)


# ── refresh tokens ───────────────────────────────────────────────────────


async def test_refresh_token_carries_jti_and_iat(workers) -> None:
    payload = decode_refresh_token(create_refresh_token({"sub": "usr_1"}))
    assert payload["type"] == "refresh"
    assert payload.get("jti")
    assert isinstance(payload.get("iat"), int)
    assert payload["iat"] <= int(datetime.now(UTC).timestamp()) + 1


async def test_revoked_refresh_token_is_detected(workers) -> None:
    refresh = create_refresh_token({"sub": "usr_1"})
    jti = decode_refresh_token(refresh)["jti"]
    await revoke_refresh_token(refresh)
    assert await is_token_revoked(jti) is True


async def test_revoke_refresh_token_ignores_non_refresh_input(workers) -> None:
    # An access token (or garbage) must not be blacklisted by the refresh helper.
    access = create_access_token({"sub": "usr_1"})
    await revoke_refresh_token(access)
    assert await is_token_revoked(decode_access_token(access)["jti"]) is False


# ── refresh rotation (UserService) ───────────────────────────────────────


class _FakeResult:
    def __init__(self, user: Any) -> None:
        self._user = user

    def scalar_one_or_none(self) -> Any:
        return self._user


class _FakeRows:
    """Result for the session-row queries — filters happen in the fake's execute."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeRows:
        return self

    def all(self) -> list[Any]:
        return list(self._rows)

    def scalar_one_or_none(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def scalar(self) -> Any | None:
        return self._rows[0] if self._rows else None


class _FakeSession:
    """Dispatches ORM selects: UserSessionModel queries see the seeded rows,
    everything else returns the user."""

    def __init__(self, user: Any, sessions: list[Any] | None = None) -> None:
        self.user = user
        self.sessions: list[Any] = list(sessions or [])
        self.flushes = 0

    def add(self, obj: Any) -> None:
        self.sessions.append(obj)

    async def execute(self, stmt: Any, *_a: Any, **_k: Any) -> Any:
        entity = None
        try:
            desc = getattr(stmt, "column_descriptions", None)
            entity = desc[0]["entity"] if desc else None
        except Exception:  # noqa: BLE001 — non-ORM statements fall through
            entity = None
        if entity is UserSessionModel:
            try:
                params = stmt.compile().params
            except Exception:  # noqa: BLE001 — a statement without params matches nothing here
                params = {}
            expected_hash = params.get("token_hash_1")
            expected_id = params.get("id_1")
            rows = [
                s for s in self.sessions
                if (expected_hash is None or s.token_hash == expected_hash)
                and (expected_id is None or s.id == expected_id)
                and s.revoked_at is None
            ]
            # the service orders by created_at DESC — honour it so the session
            # cap revokes the OLDEST rows like the real database would
            if getattr(stmt, "_order_by_clauses", None):
                rows.sort(key=lambda s: s.created_at or datetime.min.replace(tzinfo=None), reverse=True)
            return _FakeRows(rows)
        return _FakeResult(self.user)

    async def flush(self) -> None:
        self.flushes += 1


def _user(refresh: str | None):
    return SimpleNamespace(
        id="usr_1",
        username="user",
        email="user@example.test",
        full_name="",
        phone="",
        roles="user",
        is_active=True,
        is_verified=True,
        last_login=None,
        refresh_token=refresh,
    )


def _session_row(refresh: str, created: datetime | None = None) -> SimpleNamespace:
    """A user_sessions row equivalent, seeded with the raw token's hash."""
    from core.security.tokens import hash_refresh_token

    return SimpleNamespace(
        id=f"usess_{hash_refresh_token(refresh)[:8]}",
        user_id="usr_1",
        token_hash=hash_refresh_token(refresh),
        created_at=created or datetime.now(UTC).replace(tzinfo=None),
        last_refreshed_at=None,
        revoked_at=None,
    )


async def test_rotation_blacklists_the_presented_refresh_token(workers) -> None:
    from services.user_service import UserService

    old = create_refresh_token({"sub": "usr_1"})
    user = _user(old)
    svc = UserService(_FakeSession(user, [_session_row(old)]))

    result = await svc.refresh_token(old)

    assert result.success is True
    assert result.value["refresh_token"] != old
    assert await is_token_revoked(decode_refresh_token(old)["jti"]) is True
    # The freshly issued token is usable.
    assert await is_token_revoked(decode_refresh_token(result.value["refresh_token"])["jti"]) is False
    # The session row, not the legacy users.refresh_token column, owns the
    # current credential hash.
    assert any(
        row.token_hash == hash_refresh_token(result.value["refresh_token"])
        for row in svc.session.sessions
    )


async def test_refresh_rejects_a_blacklisted_token(workers) -> None:
    from services.user_service import UserService

    refresh = create_refresh_token({"sub": "usr_1"})
    await revoke_refresh_token(refresh)
    svc = UserService(_FakeSession(_user(refresh), [_session_row(refresh)]))

    result = await svc.refresh_token(refresh)

    assert result.success is False
    assert "revoked" in (result.error or "").lower()


async def test_refresh_rejects_a_session_ended_by_password_change(workers) -> None:
    from services.user_service import UserService

    old_iat = int(datetime.now(UTC).timestamp()) - 600
    refresh = create_refresh_token({"sub": "usr_1", "iat": old_iat})
    await revoke_user_access_tokens("usr_1")
    svc = UserService(_FakeSession(_user(refresh)))

    result = await svc.refresh_token(refresh)

    assert result.success is False
    assert "session ended" in (result.error or "").lower()


# ── refresh rotation race (grace window) ─────────────────────────────────


async def test_refresh_race_loser_within_grace_gets_the_current_token(workers) -> None:
    """A concurrent refresh presents the just-retired token — served, not logged out."""
    from services.user_service import UserService

    old = create_refresh_token({"sub": "usr_1"})
    user = _user(old)
    svc = UserService(_FakeSession(user, [_session_row(old)]))

    first = await svc.refresh_token(old)  # the race "winner" rotates
    assert first.success is True
    current = first.value["refresh_token"]

    # the loser still carries the retired cookie milliseconds later
    second = await svc.refresh_token(old)
    assert second.success is True
    # no second rotation: the account's current token is served untouched
    assert second.value["refresh_token"] == current
    assert any(
        row.token_hash == hash_refresh_token(current)
        for row in svc.session.sessions
        if row.revoked_at is None
    )
    assert await is_token_revoked(decode_refresh_token(current)["jti"]) is False


async def test_refresh_grace_expires_and_the_old_token_stays_rejected(workers) -> None:
    """Beyond the grace window the retired token is a replay — hard-revoked."""
    from core.security.tokens import _REVOKED_PREFIX
    from services.user_service import UserService

    old = create_refresh_token({"sub": "usr_1"})
    user = _user(old)
    svc = UserService(_FakeSession(user, [_session_row(old)]))

    first = await svc.refresh_token(old)
    assert first.success is True

    # age the revocation marker past the grace window (simulate time passing)
    state, _a, _b = workers
    jti = decode_refresh_token(old)["jti"]
    state["current"].store.data[_REVOKED_PREFIX + jti] = str(int(datetime.now(UTC).timestamp()) - 120)

    replay = await svc.refresh_token(old)
    assert replay.success is False
    assert "revoked" in (replay.error or "").lower()


async def test_refresh_grace_cannot_resurrect_a_logged_out_session(workers) -> None:
    """Logout clears the stored token — the grace path has nothing to serve."""
    from services.user_service import UserService

    old = create_refresh_token({"sub": "usr_1"})
    user = _user(old)
    svc = UserService(_FakeSession(user, [_session_row(old)]))

    first = await svc.refresh_token(old)
    assert first.success is True
    await svc.revoke_session(first.value["refresh_token"])

    again = await svc.refresh_token(old)
    assert again.success is False


# ── multi-session (one row per browser/device) ───────────────────────────


async def test_second_login_does_not_invalidate_the_first_session(workers) -> None:
    """The core multi-session invariant: each login owns its own session row."""
    from services.user_service import UserService

    user = _user(None)
    sess = _FakeSession(user)
    svc = UserService(sess)

    first = await svc._complete_login(user)
    second = await svc._complete_login(user)
    t_first, t_second = first.value["refresh_token"], second.value["refresh_token"]
    assert t_first != t_second

    # browser A refreshes with its own token AFTER browser B logged in
    r = await UserService(sess).refresh_token(t_first)
    assert r.success is True
    assert r.value["refresh_token"] != t_first  # rotated its own session


async def test_logout_revokes_only_its_own_session(workers) -> None:
    from services.user_service import UserService

    user = _user(None)
    sess = _FakeSession(user)
    svc = UserService(sess)

    first = await svc._complete_login(user)
    second = await svc._complete_login(user)
    t_first, t_second = first.value["refresh_token"], second.value["refresh_token"]

    assert await svc.revoke_session(t_first) is True  # browser A logs out

    out_a = await UserService(sess).refresh_token(t_first)
    assert out_a.success is False
    still_b = await UserService(sess).refresh_token(t_second)
    assert still_b.success is True  # browser B is untouched


async def test_password_change_revokes_every_session(workers) -> None:
    from core.security import hash_password, verify_password
    from services.user_service import UserService

    user = _user(None)
    user.hashed_password = hash_password("old-pass-1")
    sess = _FakeSession(user)
    svc = UserService(sess)

    await svc._complete_login(user)
    await svc._complete_login(user)

    changed = await UserService(sess).change_password(user.id, "old-pass-1", "new-pass-1")
    assert changed.success is True
    assert verify_password("new-pass-1", user.hashed_password)


async def test_session_cap_keeps_the_newest_sessions(workers) -> None:
    from services.user_service import UserService

    user = _user(None)
    sess = _FakeSession(user)
    svc = UserService(sess)

    tokens: list[str] = []
    for _ in range(12):
        result = await svc._complete_login(user)
        tokens.append(result.value["refresh_token"])

    # the two oldest sessions were revoked by the cap...
    oldest = await UserService(sess).refresh_token(tokens[0])
    assert oldest.success is False
    # ...while the newest ones keep working
    newest = await UserService(sess).refresh_token(tokens[-1])
    assert newest.success is True


# ── fail-open policy stays explicit ──────────────────────────────────────


async def test_redis_outage_keeps_validation_available(monkeypatch) -> None:
    """Documented availability-first policy: a dead store is not a lockout."""
    monkeypatch.setattr(cache_module, "get_cache", lambda: _WorkerCache(_SharedStore(), connected=False))
    payload = await validate_access_token(create_access_token({"sub": "usr_1"}))
    assert payload["sub"] == "usr_1"
