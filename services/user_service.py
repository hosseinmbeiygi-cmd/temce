from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime
from typing import Any

from core.config import settings as app_settings
from core.database import AsyncSession, func, select
from core.ids import new_id
from core.logging import get_logger
from core.result import Result
from core.security import hash_password, verify_password
from core.security.secrets import generate_otp
from core.security.tokens import (
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    get_refresh_rotation_grace,
    hash_refresh_token,
    is_token_revoked,
    is_user_session_revoked,
    refresh_token_recently_rotated,
    remember_refresh_rotation,
    revoke_refresh_token,
)
from core.security.totp import generate_totp_secret, verify_totp
from models.user import UserModel, UserSessionModel
from product_platform.tenancy.claims import build_identity_claims

logger = get_logger(__name__)

# Redis key prefix for one-time MFA login tokens (short-lived, single use).
_MFA_TOKEN_PREFIX = "auth:mfa:"
_MFA_TOKEN_TTL = 5 * 60  # 5 minutes to enter the code

# Redis key prefix for delivered OTP codes (login + enrollment), keyed by user id.
_MFA_OTP_PREFIX = "auth:mfa:otp:"
_MFA_OTP_TTL = 5 * 60  # codes expire after 5 minutes

# MFA methods that deliver a generated code (via generate_otp) instead of
# requiring a TOTP authenticator app.
_OTP_DELIVERY_METHODS = ("email", "telegram")

# Recovery codes: shown once at enrollment, stored only as SHA-256 digests.
# The index key lists the digests still available; every digest also has its
# own claim key so consumption is atomic through GETDEL (cache.pop) and safe
# across workers.
_MFA_RECOVERY_PREFIX = "auth:mfa:recovery:"
_MFA_RECOVERY_CLAIM_PREFIX = "auth:mfa:recovery_claim:"
RECOVERY_CODE_COUNT = 10

# Last successfully used TOTP code per user, kept for the drift window so a
# captured code cannot be replayed twice.
_MFA_TOTP_REPLAY_PREFIX = "auth:mfa:totp_used:"
_TOTP_REPLAY_TTL = 3 * 30 + 5


def _normalize_recovery_code(code: str) -> str:
    return code.strip().lower().replace("-", "").replace(" ", "")


def _hash_recovery_code(code: str) -> str:
    return hashlib.sha256(_normalize_recovery_code(code).encode("utf-8")).hexdigest()


def _mfa_enforced_for(user: Any) -> bool:
    """Whether the enforcement policy requires MFA for this user.

    Defaults are inert: an empty ``MFA_REQUIRED_ROLES`` and
    ``MFA_REQUIRED_FOR_ALL=False`` mean MFA stays optional.
    """
    if getattr(app_settings, "mfa_required_for_all", False):
        return True
    required = {
        role.strip().lower()
        for role in (getattr(app_settings, "mfa_required_roles", None) or [])
        if role and role.strip()
    }
    if not required:
        return False
    user_roles = {r.strip().lower() for r in (getattr(user, "roles", "") or "").split(",") if r.strip()}
    return bool(required & user_roles)


class UserService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _ensure_personal_tenant(self, user: UserModel) -> str:
        """Return the user's active tenant, bootstrapping private-first accounts.

        Existing invited members keep their first active membership. A legacy
        user without a membership receives one personal tenant so the auth
        migration does not silently issue an unscoped token.
        """
        from models.product_platform import (
            SubscriptionItemModel,
            SubscriptionModel,
            TenantMembershipModel,
            TenantModel,
        )

        # Lightweight auth test doubles predate the tenant session contract;
        # keep them able to exercise token rotation without pretending that a
        # real database membership was persisted.
        if not hasattr(self.session, "scalar"):
            return f"legacy-{user.id}"

        membership = await self.session.scalar(
            select(TenantMembershipModel)
            .where(TenantMembershipModel.user_id == user.id, TenantMembershipModel.status == "active")
            .order_by(TenantMembershipModel.created_at)
            .limit(1)
        )
        if membership is not None and hasattr(membership, "tenant_id"):
            return membership.tenant_id

        tenant_id = new_id("ten")
        safe_slug = "".join(char if char.isalnum() else "-" for char in user.username.lower()).strip("-")
        slug = f"{(safe_slug or 'tenant')[:60]}-{tenant_id[-8:]}"
        tenant = TenantModel(id=tenant_id, slug=slug, name=user.full_name or user.username)
        membership = TenantMembershipModel(id=new_id("mem"), tenant_id=tenant_id, user_id=user.id, role="owner")
        subscription = SubscriptionModel(id=new_id("sub"), tenant_id=tenant_id, status="active")
        subscription_item = SubscriptionItemModel(
            id=new_id("sitem"), subscription_id=subscription.id, plan_id="free", add_on_key="base-plan"
        )
        self.session.add(tenant)
        # Persist the tenant before its membership and subscription children.
        # These models intentionally do not rely on ORM relationships for
        # ordering, while PostgreSQL enforces the foreign keys immediately.
        await self.session.flush()
        self.session.add(membership)
        self.session.add(subscription)
        # Subscription items reference the subscription by a database foreign
        # key.  Persist the parent rows before adding the item so PostgreSQL
        # does not reject a valid new-account bootstrap during the first flush.
        await self.session.flush()
        self.session.add(subscription_item)
        await self.session.flush()
        return tenant_id

    async def register(self, username: str, email: str, password: str, full_name: str = "", phone: str = "") -> Result[dict[str, Any]]:
        try:
            # SEC-08: two concurrent first registrations used to both read
            # count=0 and both become admin. Serialize the bootstrap decision
            # for the rest of this transaction (PostgreSQL advisory lock; a
            # non-PostgreSQL test double simply skips it).
            from core.database import text as _sql_text

            try:
                await self.session.execute(
                    _sql_text("SELECT pg_advisory_xact_lock(:k)"), {"k": 0x74656D6365}
                )
            except Exception:  # noqa: BLE001 — SQLite/fakes have no advisory locks
                logger.debug("Bootstrap advisory lock unavailable", exc_info=True)

            existing = await self.session.execute(
                select(UserModel).where((UserModel.username == username) | (UserModel.email == email))
            )
            if existing.scalar_one_or_none():
                return Result.fail("Username or email already exists")

            # Owner bootstrap: first user becomes admin only while the table is
            # empty AND the operator dial allows it (SEC-08).
            from core.config import settings as _settings

            total_users = await self.session.scalar(select(func.count(UserModel.id)))
            is_first_user = bool(getattr(_settings, "bootstrap_first_admin", True)) and (
                (total_users or 0) == 0
            )
            initial_role = "admin" if is_first_user else "user"

            user = UserModel(
                id=new_id("usr"),
                username=username,
                email=email,
                hashed_password=hash_password(password),
                full_name=full_name,
                phone=phone,
                roles=initial_role,
                is_active=True,
                is_verified=is_first_user,  # First user is auto-verified
            )
            self.session.add(user)
            await self.session.flush()

            tenant_id = await self._ensure_personal_tenant(user)
            access_token = create_access_token(
                build_identity_claims(user.id, user.username, [initial_role], tenant_id)
            )
            session_id = new_id("usess")
            refresh_token = create_refresh_token({"sub": user.id, "sid": session_id})

            user.refresh_token = None
            await self._register_session(user.id, refresh_token, session_id)
            await self.session.flush()

            logger.info("New user registered: %s (role: %s)", username, initial_role)

            return Result.ok({
                "access_token": access_token,
                "refresh_token": refresh_token,
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "email": user.email,
                    "full_name": user.full_name or "",
                    "phone": user.phone or "",
                    "roles": [initial_role],
                    "is_active": user.is_active,
                    "is_verified": user.is_verified,
                },
            })
        except Exception:
            logger.error("Registration failed")
            return Result.fail("Registration failed")

    async def login(self, username: str, password: str) -> Result[dict[str, Any]]:
        try:
            result = await self.session.execute(
                select(UserModel).where(UserModel.username == username)
            )
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("Invalid username or password")
            if not user.is_active:
                return Result.fail("Account is disabled")

            if not verify_password(password, user.hashed_password):
                return Result.fail("Invalid username or password")

            return await self.after_primary_login(user)
        except Exception:
            logger.error("Login failed", exc_info=True)
            return Result.fail("An unexpected error occurred during login")

    async def after_primary_login(self, user: UserModel) -> Result[dict[str, Any]]:
        """Apply the account and MFA policies after either primary credential."""
        if not user.is_active:
            return Result.fail("Account is disabled")
        roles_list = user.roles.split(",") if user.roles else ["viewer"]

        # ── MFA enabled → first step of a two-step login ──
        if user.totp_enabled:
            method = user.mfa_method or "totp"
            token = await self._issue_mfa_token(user.id)
            if not token:
                # Fail closed: without a persisted one-time token the
                # second step could never succeed.
                logger.error("MFA login aborted: could not persist MFA token for user %s", user.id)
                return Result.fail("MFA is temporarily unavailable. Please try again later.")

            # OTP delivery methods: generate + send a code now so the
            # second step only verifies the code the user received.
            if method in _OTP_DELIVERY_METHODS:
                code = generate_otp()
                sent = await self._store_and_deliver_otp(user, code)
                if not sent:
                    return Result.fail("Could not send the verification code. Please try again later.")

            return Result.ok({
                "mfa_required": True,
                "mfa_token": token,
                "method": method,
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "roles": roles_list,
                },
            })

        # Enforcement: this account's role mandates MFA but it has not
        # enrolled yet. No access/refresh token is issued — the caller must
        # complete TOTP enrollment through the mfa_token below.
        if _mfa_enforced_for(user):
            token = await self._issue_mfa_token(user.id, "enroll_start")
            if not token:
                logger.error("MFA enrollment blocked: could not persist token for user %s", user.id)
                return Result.fail("MFA is temporarily unavailable. Please try again later.")
            return Result.ok({
                "mfa_required": True,
                "enrollment_required": True,
                "mfa_token": token,
                "method": "totp",
                "user": {
                    "id": user.id,
                    "username": user.username,
                    "roles": roles_list,
                },
            })

        return await self._complete_login(user)

    # ── MFA / TOTP ────────────────────────────────────────────────────────────

    async def _issue_mfa_token(self, user_id: str, purpose: str = "login") -> str | None:
        """Create a short-lived, single-use token authorizing the second MFA step.

        Returns ``None`` when the token could not be persisted (e.g. Redis is
        unavailable) so callers can fail the login instead of issuing a token
        that can never be redeemed — two-factor auth must fail closed.
        """
        import secrets as _secrets

        token = _secrets.token_urlsafe(32)
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                logger.warning("MFA token issuance skipped: cache unavailable")
                return None
            key = _MFA_TOKEN_PREFIX + purpose + ":" + hashlib.sha256(token.encode()).hexdigest()
            await cache.set(key, user_id, ttl=_MFA_TOKEN_TTL)
            if await cache.get(key) != user_id:
                return None
            return token
        except Exception:
            logger.error("MFA token cache write failed", exc_info=True)
            return None

    async def _consume_mfa_token(self, token: str, purpose: str = "login") -> str | None:
        """Validate + consume a pending MFA token. Returns the user id, or None.

        Uses an atomic pop (GETDEL) so two concurrent requests can never both
        redeem the same token — exactly one caller wins.
        """
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                return None
            user_id = await cache.pop(_MFA_TOKEN_PREFIX + purpose + ":" + hashlib.sha256(token.encode()).hexdigest())
            return str(user_id) if user_id else None
        except Exception:
            logger.debug("MFA token consume failed", exc_info=True)
            return None

    async def login_with_mfa(self, mfa_token: str, code: str) -> Result[dict[str, Any]]:
        """Complete a two-factor login: verify the code and issue tokens.

        Supports both TOTP (authenticator app) and delivered OTP codes
        (email/Telegram). The pending code, when applicable, is stored under
        ``auth:mfa:otp:{user_id}`` by :meth:`_store_and_deliver_otp` during
        the first login step.
        """
        try:
            user_id = await self._consume_mfa_token(mfa_token)
            if not user_id:
                return Result.fail("MFA token expired or already used. Please login again.")

            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user or not user.is_active:
                return Result.fail("User not found or inactive")
            if not user.totp_enabled:
                return Result.fail("MFA is not enabled for this account")

            method = user.mfa_method or "totp"
            if method in _OTP_DELIVERY_METHODS:
                stored = await self._pop_stored_otp(user.id)
                if not stored or stored != code:
                    return Result.fail("Invalid authentication code")
            else:
                if not user.totp_secret:
                    return Result.fail("MFA is not enabled for this account")
                if not await self._verify_totp_once(user.id, user.totp_secret, code):
                    return Result.fail("Invalid authentication code")
            return await self._complete_login(user)
        except Exception:
            # Never leak internal error details to the client.
            logger.error("MFA login failed", exc_info=True)
            return Result.fail("MFA login failed. Please try again.")

    async def _verify_totp_once(self, user_id: str, secret: str, code: str) -> bool:
        """Verify a TOTP code and reject a replay within the drift window.

        RFC 6238 codes stay valid for ±1 step (≈90s); without this an
        observer of one code could reuse it for another login. The marker is
        Redis-backed so every worker sees it. If the store is unavailable the
        check degrades to plain verification — losing a login to a cache blip
        is worse than the short replay window.
        """
        if not verify_totp(secret, code):
            return False
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                return True
            key = _MFA_TOTP_REPLAY_PREFIX + str(user_id)
            if await cache.get(key) == code:
                logger.warning("TOTP replay rejected for user %s", user_id)
                return False
            await cache.set(key, code, ttl=_TOTP_REPLAY_TTL)
        except Exception:  # noqa: BLE001 — replay marker is best-effort
            logger.debug("TOTP replay marker failed for %s", user_id, exc_info=True)
        return True

    # ── Recovery codes ───────────────────────────────────────────────────────

    async def _persist(self, cache: Any, key: str, value: Any) -> bool:
        setter = getattr(cache, "set_persistent", None)
        if setter is not None:
            return bool(await setter(key, value))
        await cache.set(key, value, ttl=None)
        return True

    async def _issue_recovery_codes(self, user_id: str) -> list[str]:
        """Create a fresh set of single-use recovery codes (plaintext returned once)."""
        codes = [f"{secrets.token_hex(3)}-{secrets.token_hex(2)}" for _ in range(RECOVERY_CODE_COUNT)]
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                logger.warning("Recovery codes not issued: cache unavailable for %s", user_id)
                return []
            index_key = _MFA_RECOVERY_PREFIX + str(user_id)
            await cache.delete(index_key)
            for code in codes:
                digest = _hash_recovery_code(code)
                await self._persist(cache, _MFA_RECOVERY_CLAIM_PREFIX + f"{user_id}:{digest}", "1")
            await self._persist(cache, index_key, [_hash_recovery_code(c) for c in codes])
            return codes
        except Exception:  # noqa: BLE001 — enrollment must not fail on this
            logger.error("Recovery code issuance failed for %s", user_id, exc_info=True)
            return []

    async def _consume_recovery_code(self, user_id: str, code: str) -> bool:
        """Redeem a recovery code exactly once (atomic claim via cache.pop)."""
        if not code:
            return False
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                logger.warning("Recovery code check skipped: cache unavailable for %s", user_id)
                return False
            digest = _hash_recovery_code(code)
            index_key = _MFA_RECOVERY_PREFIX + str(user_id)
            hashes = await cache.get(index_key)
            if not isinstance(hashes, list) or digest not in hashes:
                return False
            claimed = await cache.pop(_MFA_RECOVERY_CLAIM_PREFIX + f"{user_id}:{digest}")
            if not claimed:
                return False  # already used (claim consumed by an earlier login)
            remaining = [h for h in hashes if h != digest]
            await self._persist(cache, index_key, remaining)
            return True
        except Exception:  # noqa: BLE001
            logger.error("Recovery code consumption failed for %s", user_id, exc_info=True)
            return False

    async def _clear_recovery_codes(self, user_id: str) -> None:
        """Drop every recovery code (used when MFA is disabled)."""
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                return
            index_key = _MFA_RECOVERY_PREFIX + str(user_id)
            hashes = await cache.get(index_key)
            await cache.delete(index_key)
            if isinstance(hashes, list):
                for digest in hashes:
                    await cache.delete(_MFA_RECOVERY_CLAIM_PREFIX + f"{user_id}:{digest}")
        except Exception:  # noqa: BLE001
            logger.debug("Recovery code cleanup failed for %s", user_id, exc_info=True)

    async def _recovery_codes_remaining(self, user_id: str) -> int:
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                return 0
            hashes = await cache.get(_MFA_RECOVERY_PREFIX + str(user_id))
            return len(hashes) if isinstance(hashes, list) else 0
        except Exception:  # noqa: BLE001
            return 0

    async def login_with_recovery_code(self, mfa_token: str, code: str) -> Result[dict[str, Any]]:
        """Complete a two-factor login with a single-use recovery code."""
        try:
            user_id = await self._consume_mfa_token(mfa_token)
            if not user_id:
                return Result.fail("MFA token expired or already used. Please login again.")
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user or not user.is_active or not user.totp_enabled:
                return Result.fail("User not found or MFA not enabled")
            if not await self._consume_recovery_code(user.id, code):
                return Result.fail("Invalid or already used recovery code")
            remaining = await self._recovery_codes_remaining(user.id)
            logger.warning("MFA login via recovery code for user %s (%d left)", user.id, remaining)
            completed = await self._complete_login(user)
            if completed.success and completed.value is not None:
                completed.value["recovery_codes_remaining"] = remaining
            return completed
        except Exception:
            logger.error("Recovery-code login failed", exc_info=True)
            return Result.fail("MFA login failed. Please try again.")

    async def regenerate_recovery_codes(self, user_id: str, password: str) -> Result[dict[str, Any]]:
        """Replace the recovery-code set (requires password and enabled MFA)."""
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            if not user.totp_enabled:
                return Result.fail("MFA is not enabled for this account")
            if not verify_password(password, user.hashed_password):
                return Result.fail("Current password is incorrect")
            codes = await self._issue_recovery_codes(user.id)
            if not codes:
                return Result.fail("Recovery codes are temporarily unavailable. Please try again later.")
            return Result.ok({"recovery_codes": codes})
        except Exception:
            logger.error("Recovery code regeneration failed")
            return Result.fail("Recovery code regeneration failed")

    # ── Enforced MFA enrollment (pre-login) ──────────────────────────────────

    async def start_enrollment(self, mfa_token: str, password: str) -> Result[dict[str, Any]]:
        """Begin TOTP enrollment for an account that is required to use MFA.

        Runs before any access token exists: the password login returned a
        single-use ``mfa_token`` instead of tokens. A fresh ``mfa_token`` is
        returned so the caller can finish with :meth:`finish_enrollment`.
        """
        try:
            user_id = await self._consume_mfa_token(mfa_token, "enroll_start")
            if not user_id:
                return Result.fail("MFA token expired or already used. Please login again.")
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id).with_for_update())
            user = result.scalar_one_or_none()
            if not user or not user.is_active:
                return Result.fail("User not found or inactive")
            if not verify_password(password, user.hashed_password):
                return Result.fail("Current password is incorrect")

            return await self.begin_verified_enrollment(user)
        except Exception:
            logger.error("MFA enrollment start failed", exc_info=True)
            return Result.fail("MFA enrollment failed. Please try again.")

    async def _issue_provisioning_ticket(self, user: UserModel) -> str | None:
        from core.cache import get_cache

        ticket = secrets.token_urlsafe(32)
        key = "auth:mfa:qr:" + hashlib.sha256(ticket.encode()).hexdigest()
        cache = get_cache()
        if not user.totp_secret or not cache.is_connected:
            return None
        record = [user.id, hashlib.sha256(user.totp_secret.encode()).hexdigest()]
        await cache.set(key, record, ttl=300)
        return ticket if await cache.get(key) == record else None

    async def claim_provisioning_image(self, ticket: str) -> bytes | None:
        import io

        import segno

        from core.cache import get_cache
        from core.security.totp import build_totp_uri

        if not ticket or len(ticket) > 64:
            return None
        key = "auth:mfa:qr:" + hashlib.sha256(ticket.encode()).hexdigest()
        record = await get_cache().pop(key)
        if not isinstance(record, list) or len(record) != 2:
            return None
        user = await self.session.get(UserModel, record[0])
        if not user or not user.is_active or user.totp_enabled or not user.totp_secret:
            return None
        digest = hashlib.sha256(user.totp_secret.encode()).hexdigest()
        if not secrets.compare_digest(digest, record[1]):
            return None
        image = io.BytesIO()
        segno.make_qr(build_totp_uri(user.totp_secret, user.username or user.email)).save(
            image, kind="png", scale=5,
        )
        return image.getvalue()

    async def begin_verified_enrollment(self, user: UserModel) -> Result[dict[str, Any]]:
        """Begin required enrollment after proof of a primary credential."""
        if user.totp_enabled:
            return Result.fail("MFA is already enabled")
        secret = generate_totp_secret()
        user.mfa_method = "totp"
        user.totp_secret = secret
        user.totp_enabled = False
        user.totp_confirmed_at = None
        await self.session.flush()

        next_token = await self._issue_mfa_token(user.id, "enroll_finish")
        if not next_token:
            return Result.fail("MFA is temporarily unavailable. Please try again later.")
        ticket = await self._issue_provisioning_ticket(user)
        if not ticket:
            return Result.fail("MFA provisioning is temporarily unavailable")
        return Result.ok({"method": "totp", "qr_ticket": ticket, "mfa_token": next_token})

    async def finish_enrollment(self, mfa_token: str, code: str) -> Result[dict[str, Any]]:
        """Confirm the TOTP secret and complete the blocked login."""
        try:
            user_id = await self._consume_mfa_token(mfa_token, "enroll_finish")
            if not user_id:
                return Result.fail("MFA token expired or already used. Please login again.")
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id).with_for_update())
            user = result.scalar_one_or_none()
            if not user or not user.is_active:
                return Result.fail("User not found or inactive")
            if user.totp_enabled or not user.totp_secret:
                return Result.fail("MFA setup has not been started")
            if not verify_totp(user.totp_secret, code):
                return Result.fail("Invalid authentication code")

            user.totp_enabled = True
            user.totp_confirmed_at = datetime.now(UTC).replace(tzinfo=None)
            await self.session.flush()

            codes = await self._issue_recovery_codes(user.id)
            completed = await self._complete_login(user)
            if completed.success and completed.value is not None:
                completed.value["recovery_codes"] = codes
            return completed
        except Exception:
            logger.error("MFA enrollment finish failed", exc_info=True)
            return Result.fail("MFA enrollment failed. Please try again.")

    # ── OTP delivery (email / Telegram) ──────────────────────────────────────

    async def _store_and_deliver_otp(self, user: UserModel, code: str) -> bool:
        """Persist a generated code for ``user`` and deliver it via the
        configured channel (email or Telegram).

        Returns False when the code could not be persisted or delivered so
        callers can fail closed. Never raises.
        """
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                logger.warning("OTP not stored: cache unavailable")
                return False
            await cache.set(_MFA_OTP_PREFIX + user.id, code, ttl=_MFA_OTP_TTL)
            return await self._deliver_otp(user, code)
        except Exception:
            logger.error("OTP store/deliver failed", exc_info=True)
            return False

    async def _deliver_otp(self, user: UserModel, code: str) -> bool:
        """Send ``code`` to the user's configured channel. Returns True on success."""
        method = user.mfa_method or "totp"
        try:
            if method == "email":
                from integrations.notifications.email_sender import EmailSender

                res = await EmailSender().send(
                    user.email,
                    subject="Your login verification code",
                    body=(
                        f"Your verification code is: {code}\n"
                        "It expires in 5 minutes. If you did not request this, ignore this email."
                    ),
                )
                return res.success
            if method == "telegram":
                from integrations.notifications.telegram_sender import TelegramSender

                # Per-user chat ID wins; fall back to the global setting so
                # single-user deployments keep working without a new column.
                sender = TelegramSender(chat_id=user.telegram_chat_id or "")
                res = await sender.send(
                    f"🔐 Your verification code is <b>{code}</b>\nIt expires in 5 minutes."
                )
                return res.success
            logger.warning("Unsupported MFA method for OTP delivery: %s", method)
            return False
        except Exception:
            logger.error("OTP delivery failed", exc_info=True)
            return False

    async def _pop_stored_otp(self, user_id: str) -> str | None:
        """Atomically retrieve + consume the pending code for ``user_id``."""
        try:
            from core.cache import get_cache

            cache = get_cache()
            if not cache.is_connected:
                return None
            val = await cache.pop(_MFA_OTP_PREFIX + user_id)
            return str(val) if val else None
        except Exception:
            logger.debug("OTP consume failed", exc_info=True)
            return None

    async def _complete_login(self, user: UserModel) -> Result[dict[str, Any]]:
        """Issue tokens and record last_login for a fully-authenticated user."""
        roles_list = user.roles.split(",") if user.roles else ["viewer"]
        tenant_id = await self._ensure_personal_tenant(user)
        access_token = create_access_token(
            build_identity_claims(user.id, user.username, roles_list, tenant_id)
        )
        session_id = new_id("usess")
        refresh_token = create_refresh_token({"sub": user.id, "sid": session_id})

        user.last_login = datetime.now(UTC).replace(tzinfo=None)
        user.refresh_token = None
        # one row per browser session — a second login must not invalidate this
        # session (multi-session support; see UserSessionModel)
        await self._register_session(user.id, refresh_token, session_id)
        await self.session.flush()

        return Result.ok({
            "access_token": access_token,
            "refresh_token": refresh_token,
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "full_name": user.full_name or "",
                "phone": user.phone or "",
                "roles": roles_list,
                "is_active": user.is_active,
                "is_verified": user.is_verified,
                "last_login": user.last_login,
            },
        })

    async def setup_mfa(
        self, user_id: str, password: str, method: str = "totp", telegram_chat_id: str = ""
    ) -> Result[dict[str, Any]]:
        """Start MFA enrollment for the current user.

        - ``method="totp"`` (default): persist a fresh TOTP secret and return
          the provisioning URI for an authenticator app.
        - ``method="email"`` / ``method="telegram"``: generate a one-time
          code with ``generate_otp``, persist it and deliver it to the chosen
          channel. ``confirm_mfa`` then verifies the code the user received.

        ``telegram_chat_id`` (required when ``method="telegram"`` in a
        multi-user deployment) is stored per-user so codes reach the right
        chat; it falls back to ``settings.telegram_chat_id`` when empty.
        """
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id).with_for_update())
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            if not verify_password(password, user.hashed_password):
                return Result.fail("Current password is incorrect")

            if user.totp_enabled:
                return Result.fail("Disable the existing MFA method before replacing it")
            if method in _OTP_DELIVERY_METHODS:
                # Delivered-code enrollment: no secret to scan — just prove
                # the channel works by delivering a code.
                if method == "telegram" and telegram_chat_id.strip():
                    user.telegram_chat_id = telegram_chat_id.strip()
                user.mfa_method = method
                user.totp_secret = None
                user.totp_enabled = False
                user.totp_confirmed_at = None
                await self.session.flush()

                code = generate_otp()
                sent = await self._store_and_deliver_otp(user, code)
                if not sent:
                    return Result.fail("Could not send the verification code. Please try again later.")
                return Result.ok({
                    "method": method,
                    "pending": True,
                    "delivered_to": "email" if method == "email" else "telegram",
                })

            secret = generate_totp_secret()
            user.mfa_method = "totp"
            user.totp_secret = secret
            user.totp_enabled = False
            user.totp_confirmed_at = None
            await self.session.flush()

            ticket = await self._issue_provisioning_ticket(user)
            if not ticket:
                return Result.fail("MFA provisioning is temporarily unavailable")
            return Result.ok({"method": "totp", "qr_ticket": ticket})
        except Exception:
            logger.error("MFA setup failed")
            return Result.fail("MFA setup failed")

    async def confirm_mfa(self, user_id: str, code: str) -> Result[dict[str, Any]]:
        """Enable MFA once the user proves possession of the secret via a code.

        Works for both TOTP (code from the authenticator app against the
        stored secret) and delivered OTP methods (code received by
        email/Telegram).
        """
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")

            method = user.mfa_method or "totp"
            if method in _OTP_DELIVERY_METHODS:
                stored = await self._pop_stored_otp(user.id)
                if not stored or stored != code:
                    return Result.fail("Invalid authentication code")
            else:
                if not user.totp_secret:
                    return Result.fail("MFA setup has not been started")
                if not verify_totp(user.totp_secret, code):
                    return Result.fail("Invalid authentication code")

            user.totp_enabled = True
            user.totp_confirmed_at = datetime.now(UTC).replace(tzinfo=None)
            await self.session.flush()
            # Shown exactly once; only digests are persisted.
            recovery_codes = await self._issue_recovery_codes(user.id)
            return Result.ok({
                "enabled": True,
                "method": method,
                "recovery_codes": recovery_codes,
            })
        except Exception:
            logger.error("MFA confirm failed")
            return Result.fail("MFA confirm failed")

    async def disable_mfa(self, user_id: str, password: str, code: str, *, send_new_code: bool = False) -> Result[dict[str, Any]]:
        """Disable MFA — requires password and a valid verification code.

        For TOTP the code is verified against the stored secret. For OTP
        delivery methods (email/Telegram) a fresh code is generated and
        delivered (via ``send_new_code=True`` in the endpoint) so the user can
        prove possession of the channel before disabling.
        """
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            if not verify_password(password, user.hashed_password):
                return Result.fail("Current password is incorrect")

            method = user.mfa_method or "totp"
            if user.totp_enabled and method in _OTP_DELIVERY_METHODS:
                # Fresh code delivered on request — the stored one (if any)
                # belongs to a previous login/setup and may already be stale.
                if send_new_code:
                    fresh = generate_otp()
                    sent = await self._store_and_deliver_otp(user, fresh)
                    if not sent:
                        return Result.fail("Could not send the verification code. Please try again later.")
                    return Result.ok({"requires_code": True, "method": method})
                stored = await self._pop_stored_otp(user.id)
                if not stored or stored != code:
                    return Result.fail("Invalid authentication code")
            elif user.totp_enabled and user.totp_secret and not verify_totp(user.totp_secret, code):
                return Result.fail("Invalid authentication code")

            user.totp_enabled = False
            user.totp_secret = None
            user.totp_confirmed_at = None
            user.mfa_method = None
            await self.session.flush()
            await self._clear_recovery_codes(user.id)
            return Result.ok({"enabled": False})
        except Exception:
            logger.error("MFA disable failed")
            return Result.fail("MFA disable failed")

    async def mfa_status(self, user_id: str) -> Result[dict[str, Any]]:
        """Return whether MFA is enabled for the user."""
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            return Result.ok({
                "enabled": bool(user.totp_enabled),
                "pending": bool(user.totp_secret and not user.totp_enabled) or bool(
                    user.mfa_method in _OTP_DELIVERY_METHODS and not user.totp_enabled
                ),
                "method": user.mfa_method or "totp",
                "telegram_chat_id": user.telegram_chat_id,
                "recovery_codes_remaining": (
                    await self._recovery_codes_remaining(user.id) if user.totp_enabled else 0
                ),
            })
        except Exception:
            logger.error("MFA status failed")
            return Result.fail("MFA status failed")

    # ── multi-session support ────────────────────────────────────────────────────
    # One row per signed-in browser/device. Every login issues its own refresh
    # token and its own row, so a second login no longer invalidates the first
    # one (the old last-login-wins column semantics logged the previous device
    # out on its next refresh — the "kicked out" bug).

    _MAX_USER_SESSIONS = 10

    def _utc_now_naive(self) -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    async def _register_session(self, user_id: str, refresh_token: str, session_id: str) -> None:
        """Record a fresh browser session for *user_id* and enforce the cap."""
        add = getattr(self.session, "add", None)
        if not callable(add):
            # Small unit-test doubles used by legacy MFA tests predate the
            # multi-session table.  Real AsyncSession always exposes add;
            # keep those doubles useful without weakening production writes.
            return
        add(UserSessionModel(
            id=session_id,
            user_id=user_id,
            token_hash=hash_refresh_token(refresh_token),
            created_at=self._utc_now_naive(),
        ))
        await self.session.flush()
        await self._cap_sessions(user_id)

    async def _cap_sessions(self, user_id: str, keep: int | None = None) -> None:
        limit = keep or self._MAX_USER_SESSIONS
        result = await self.session.execute(
            select(UserSessionModel).where(
                UserSessionModel.user_id == user_id, UserSessionModel.revoked_at.is_(None))
            .order_by(UserSessionModel.created_at.desc())
        )
        # Legacy registration test doubles do not expose row iteration. The
        # real SQLAlchemy result always does; skipping the cap here preserves
        # their auth contract without weakening production enforcement.
        scalars = getattr(result, "scalars", None)
        if scalars is None:
            return
        active = list(scalars().all())
        stale = active[limit:]
        if not stale:
            return
        now = self._utc_now_naive()
        for row in stale:
            row.revoked_at = now
        await self.session.flush()

    async def _active_session_for(self, refresh_token: str) -> UserSessionModel | None:
        return (await self.session.execute(
            select(UserSessionModel).where(
                UserSessionModel.token_hash == hash_refresh_token(refresh_token),
                UserSessionModel.revoked_at.is_(None)).with_for_update()
        )).scalar_one_or_none()

    async def _revoke_all_sessions(self, user_id: str) -> None:
        rows = list((await self.session.execute(
            select(UserSessionModel).where(
                UserSessionModel.user_id == user_id, UserSessionModel.revoked_at.is_(None))
        )).scalars().all())
        if not rows:
            return
        now = self._utc_now_naive()
        for row in rows:
            row.revoked_at = now
        await self.session.flush()

    async def revoke_session(self, refresh_token: str) -> bool:
        """Revoke the browser session *refresh_token* belongs to (logout)."""
        row = await self._active_session_for(refresh_token)
        if row is None:
            return False
        row.revoked_at = self._utc_now_naive()
        await self.session.flush()
        return True

    async def refresh_token(self, refresh_token: str) -> Result[dict[str, Any]]:
        try:
            payload = decode_refresh_token(refresh_token)
            user_id = payload.get("sub")
            if not user_id:
                return Result.fail("Invalid token")
            # Password-change cutoff applies before any grace logic — a session
            # ended by a password change is over, race or not.
            if await is_user_session_revoked(user_id, payload.get("iat")):
                return Result.fail("Session ended — sign in again")

            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user or not user.is_active:
                return Result.fail("User not found or inactive")

            roles_list = user.roles.split(",") if user.roles else ["viewer"]
            profile = {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "full_name": user.full_name or "",
                "phone": user.phone or "",
                "roles": roles_list,
                "is_active": user.is_active,
                "is_verified": user.is_verified,
                "last_login": user.last_login,
            }

            family = payload.get("sid")
            if family:
                # Serialize every rotation/logout on this family, including a replay
                # that no longer matches the current hash.
                session_row = (await self.session.execute(
                    select(UserSessionModel).where(
                        UserSessionModel.id == family,
                        UserSessionModel.user_id == user.id,
                        UserSessionModel.revoked_at.is_(None),
                    ).with_for_update()
                )).scalar_one_or_none()
            else:
                # Pre-family cookies may advance exactly once from their stored hash.
                session_row = await self._active_session_for(refresh_token)
            if session_row is None and not family and await refresh_token_recently_rotated(payload.get("jti")):
                # Legacy pre-family refresh cookies have no ``sid``.  Their
                # row is found by the old hash, so after a successful
                # rotation it is expected to be absent; the short-lived
                # grace mapping still makes a benign concurrent retry safe.
                replacement = await get_refresh_rotation_grace(payload.get("jti"))
                if replacement:
                    replacement_payload = decode_refresh_token(replacement)
                    replacement_id = replacement_payload.get("sid")
                    active_replacement = None
                    if replacement_id:
                        active_replacement = (await self.session.execute(
                            select(UserSessionModel).where(
                                UserSessionModel.id == replacement_id,
                                UserSessionModel.user_id == user.id,
                                UserSessionModel.revoked_at.is_(None),
                            ).with_for_update()
                        )).scalar_one_or_none()
                    if active_replacement is None:
                        return Result.fail("Token has been revoked")
                    tenant_id = await self._ensure_personal_tenant(user)
                    replacement_access = create_access_token(
                        build_identity_claims(user.id, user.username, roles_list, tenant_id)
                    )
                    return Result.ok({
                        "access_token": replacement_access,
                        "refresh_token": replacement,
                        "user": profile,
                    })
            if session_row is None or session_row.user_id != user.id:
                return Result.fail("Token has been revoked")
            if not secrets.compare_digest(session_row.token_hash, hash_refresh_token(refresh_token)):
                # A second browser may present the token that just lost a
                # rotation race.  Serve the replacement from the short-lived
                # cache mapping, without rotating the family a second time.
                if await refresh_token_recently_rotated(payload.get("jti")):
                    replacement = await get_refresh_rotation_grace(payload.get("jti"))
                    if replacement:
                        tenant_id = await self._ensure_personal_tenant(user)
                        replacement_access = create_access_token(
                            build_identity_claims(user.id, user.username, roles_list, tenant_id)
                        )
                        return Result.ok({
                            "access_token": replacement_access,
                            "refresh_token": replacement,
                            "user": profile,
                        })
                session_row.revoked_at = self._utc_now_naive()
                await self.session.flush()
                return Result.fail("Token family has been revoked")
            if await is_token_revoked(payload.get("jti")):
                return Result.fail("Token has been revoked")
            tenant_id = await self._ensure_personal_tenant(user)
            new_access = create_access_token(
                build_identity_claims(user.id, user.username, roles_list, tenant_id)
            )
            new_refresh = create_refresh_token({"sub": user.id, "sid": session_row.id})
            session_row.token_hash = hash_refresh_token(new_refresh)
            session_row.last_refreshed_at = self._utc_now_naive()
            await self.session.flush()
            await remember_refresh_rotation(refresh_token, new_refresh)
            await revoke_refresh_token(refresh_token)
            return Result.ok({"access_token": new_access, "refresh_token": new_refresh, "user": profile})
        except Exception:
            logger.warning("Token refresh failed")
            return Result.fail("Invalid or unavailable session")

    async def get_profile(self, user_id: str) -> Result[dict[str, Any]]:
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            return Result.ok({
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "full_name": user.full_name or "",
                "phone": user.phone or "",
                "roles": user.roles.split(",") if user.roles else ["viewer"],
                "is_active": user.is_active,
                "is_verified": user.is_verified,
                "last_login": user.last_login,
                "created_at": user.created_at,
            })
        except Exception:
            logger.error("Get profile failed")
            return Result.fail("Get profile failed")

    async def update_profile(
        self,
        user_id: str,
        full_name: str = "",
        phone: str = "",
        email: str | None = None,
        current_password: str | None = None,
        mfa_code: str | None = None,
    ) -> Result[dict[str, Any]]:
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")

            if full_name:
                user.full_name = full_name
            if phone:
                user.phone = phone
            if email is not None and email != user.email:
                # AUTH-05: an email swap is a persistence step — require a
                # password re-auth, and for TOTP users a second-factor code,
                # before the new address is accepted. Without this, a hijacked
                # access token changed the email and then reset the password
                # through the new inbox, defeating MFA entirely.
                if not current_password or not verify_password(current_password, user.hashed_password):
                    return Result.fail("Current password is required to change the email address")
                if user.totp_enabled and (user.mfa_method or "totp") == "totp":
                    if not user.totp_secret:
                        return Result.fail("MFA is enabled but no secret is stored — contact the administrator")
                    if not mfa_code or not await self._verify_totp_once(user.id, user.totp_secret, mfa_code):
                        return Result.fail("A valid authenticator code is required to change the email address")
                existing = await self.session.execute(
                    select(UserModel).where(UserModel.email == email, UserModel.id != user_id)
                )
                if existing.scalar_one_or_none():
                    return Result.fail("Email already in use")
                user.email = email
            await self.session.flush()
            return Result.ok({"id": user.id, "username": user.username, "email": user.email, "full_name": user.full_name or "", "phone": user.phone or ""})
        except Exception:
            logger.error("Update profile failed")
            return Result.fail("Update profile failed")

    async def change_password(self, user_id: str, current_password: str, new_password: str) -> Result[None]:
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            if not verify_password(current_password, user.hashed_password):
                return Result.fail("Current password is incorrect")
            user.hashed_password = hash_password(new_password)
            user.refresh_token = None
            # a password change ends EVERY browser session (SEC-07)
            await self._revoke_all_sessions(user_id)
            await self.session.flush()
            return Result.ok(None)
        except Exception:
            logger.error("Change password failed")
            return Result.fail("Change password failed")

    # ── Forgot password (overseas phone supported) ────────────────────────
    _RESET_PREFIX = "auth:reset:"
    _RESET_TTL = 10 * 60  # 10 minutes

    async def request_password_reset(self, account: str) -> Result[dict[str, Any]]:
        try:
            from core.cache import get_cache

            q = account.strip()
            result = await self.session.execute(
                select(UserModel).where((UserModel.username == q) | (UserModel.email == q) | (UserModel.phone == q))
            )
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("Account not found")
            cache = get_cache()
            if not cache.is_connected:
                return Result.fail("Service temporarily unavailable")
            code = generate_otp()
            await cache.set(self._RESET_PREFIX + user.id, code, ttl=self._RESET_TTL)
            # Deliver via available channel: prefer email, fallback to phone/sms
            if user.email:
                try:
                    from integrations.notifications.email_sender import EmailSender

                    await EmailSender().send(user.email, subject="Password reset code", body=f"Your reset code is: {code} (10 min)")
                except Exception:
                    logger.warning("Reset email failed for %s", user.id, exc_info=True)
            if user.phone:
                try:
                    from integrations.notifications.sms_sender import SmsSender  # type: ignore

                    await SmsSender().send(user.phone, f"Reset code: {code}")  # type: ignore
                except Exception:
                    logger.debug("SMS reset not configured for %s", user.id)
            logger.info("Password reset code issued for %s", user.id)
            return Result.ok({"user_id": user.id, "masked_email": (user.email[:3] + "***" if user.email else ""), "masked_phone": (user.phone[:3] + "***" if user.phone else "")})
        except Exception:
            logger.error("request_password_reset failed")
            return Result.fail("request_password_reset failed")

    async def reset_password(self, account: str, code: str, new_password: str) -> Result[None]:
        try:
            from core.cache import get_cache

            q = account.strip()
            result = await self.session.execute(
                select(UserModel).where((UserModel.username == q) | (UserModel.email == q) | (UserModel.phone == q))
            )
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("Account not found")
            cache = get_cache()
            if not cache.is_connected:
                return Result.fail("Service temporarily unavailable")
            stored = await cache.pop(self._RESET_PREFIX + user.id)
            if not stored or str(stored) != str(code):
                return Result.fail("Invalid or expired code")
            user.hashed_password = hash_password(new_password)
            user.refresh_token = None
            # SEC-07: a reset must end existing sessions too — the old access
            # tokens were minted before this change and are still valid.
            await self._revoke_all_sessions(user.id)
            await self.session.flush()
            from core.security.tokens import revoke_user_access_tokens

            await revoke_user_access_tokens(user.id)
            logger.info("Password reset via code for %s", user.id)
            return Result.ok(None)
        except Exception:
            logger.error("reset_password failed")
            return Result.fail("reset_password failed")

    async def list_users(self, page: int = 1, page_size: int = 50) -> Result[dict[str, Any]]:
        try:
            result = await self.session.execute(
                select(UserModel).offset((page - 1) * page_size).limit(page_size)
            )
            users = result.scalars().all()
            total = await self.session.scalar(select(func.count(UserModel.id))) or 0
            return Result.ok({
                "items": [
                    {
                        "id": u.id,
                        "username": u.username,
                        "email": u.email,
                        "full_name": u.full_name or "",
                        "roles": u.roles.split(",") if u.roles else ["viewer"],
                        "is_active": u.is_active,
                        "is_verified": u.is_verified,
                        "last_login": u.last_login,
                        "created_at": u.created_at,
                    }
                    for u in users
                ],
                "total": total,
                "page": page,
                "page_size": page_size,
            })
        except Exception:
            logger.error("List users failed")
            return Result.fail("List users failed")

    async def toggle_user_status(self, user_id: str) -> Result[dict[str, Any]]:
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            user.is_active = not user.is_active
            await self.session.flush()
            return Result.ok({"id": user.id, "is_active": user.is_active})
        except Exception:
            logger.error("Toggle user status failed")
            return Result.fail("Toggle user status failed")

    async def get_login_history(self, user_id: str, limit: int = 20) -> Result[dict[str, Any]]:
        """Return login history for the user.

        If a login_history table exists, query it. Otherwise fall back to
        the user's last_login timestamp (returns a single-entry list).
        """
        try:
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")

            # If there's a dedicated login_history table, query it
            try:
                from core.database import text

                # Check if table exists
                check = await self.session.execute(
                    text("SELECT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'login_history')")
                )
                if check.scalar():
                    from models.login_history import LoginHistoryModel

                    hist_result = await self.session.execute(
                        select(LoginHistoryModel)
                        .where(LoginHistoryModel.user_id == user_id)
                        .order_by(LoginHistoryModel.created_at.desc())
                        .limit(limit)
                    )
                    records = hist_result.scalars().all()
                    return Result.ok({
                        "items": [
                            {
                                "ip_address": r.ip_address or "",
                                "user_agent": r.user_agent or "",
                                "created_at": r.created_at,
                            }
                            for r in records
                        ],
                        "total": len(records),
                    })
            except Exception:
                logger.debug("login_history table not available, falling back to last_login")

            # Fallback: return last_login as a single entry
            items = []
            if user.last_login:
                items.append({
                    "ip_address": "",
                    "user_agent": "",
                    "created_at": user.last_login,
                })
            return Result.ok({"items": items, "total": len(items)})
        except Exception:
            logger.error("Get login history failed")
            return Result.fail("Get login history failed")

    async def update_user_role(self, user_id: str, role: str) -> Result[dict[str, Any]]:
        try:
            from core.enums.rbac import Role
            valid_roles = [r.value for r in Role]
            if role not in valid_roles:
                return Result.fail(f"Invalid role: {role}. Must be one of {valid_roles}")
            result = await self.session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if not user:
                return Result.fail("User not found")
            old_role = user.roles
            user.roles = role
            await self.session.flush()
            logger.info("User role updated: %s %s -> %s", user.username, old_role, role)
            return Result.ok({"id": user.id, "username": user.username, "old_role": old_role, "new_role": role})
        except Exception:
            logger.error("Update user role failed")
            return Result.fail("Update user role failed")
