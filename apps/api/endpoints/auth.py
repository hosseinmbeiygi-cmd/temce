from __future__ import annotations

from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.dependencies import current_user_id, get_current_user, require_roles
from core.config import settings
from core.database import get_session
from core.logging import get_logger
from core.rate_limit import get_rate_limiter
from core.security import google_login as google
from core.security.client_ip import get_client_ip as _get_client_ip
from schemas.api.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    GoogleMFARecoveryRequest,
    LoginRequest,
    MFADisableRequest,
    MFAEnrollFinishRequest,
    MFAEnrollStartRequest,
    MFALoginRequest,
    MFARecoveryRequest,
    MFARegenerateRecoveryRequest,
    MFASetupRequest,
    MFAStatusResponse,
    MFAVerifyRequest,
    RegisterRequest,
    ResetPasswordRequest,
    UpdateProfileRequest,
    UserResponse,
)
from schemas.common.responses import ApiResponse
from services.user_service import UserService

logger = get_logger(__name__)
router = APIRouter()


# Strict rate limits for auth endpoints to prevent brute-force attacks.
# Each entry is (max_calls, window_seconds). Limits are enforced through the
# Redis-backed sliding window (allow_async) so every worker/replica shares one
# bucket per client IP (AUTH-06: the previous in-memory counters multiplied by
# the worker count and reset on every restart). Keys are registered lazily on
# first request; the limiter's in-memory path is only a fallback when Redis is
# unavailable.
_AUTH_LIMITS: dict[str, tuple[int, int]] = {
    "login": (20, 60),            # 20 attempts per 60s per IP — matches the
                                  # middleware limit; see endpoint_rate_limits
    "register": (3, 60),          # 3 attempts per 60s per IP
    "change_password": (3, 60),   # 3 attempts per 60s per IP
    # TOTP codes are 6 digits — a strict cap prevents brute-force within
    # the 5-minute validity window of the mfa_token.
    "mfa_login": (10, 300),       # 10 attempts per 5min per IP
    # Delivering a code costs an email/Telegram message — cap to prevent
    # channel flooding by a credentialed attacker.
    "mfa_setup": (3, 300),        # 3 setups per 5min per IP
    "mfa_confirm": (5, 300),      # 5 attempts per 5min per IP
    "mfa_disable": (5, 300),      # 5 attempts per 5min per IP
    # AUTH-08: replacing the recovery-code set requires a correct password
    # anyway; the cap only prevents scripted churn of the recovery store.
    "mfa_regenerate": (3, 300),   # 3 regenerations per 5min per IP
    # AUTH-07: enforced enrollment runs between password login and token
    # issuance — the mfa_token is single-use and the password is re-verified,
    # so the cap only smooths scripted churn.
    "mfa_enroll": (5, 300),       # 5 enroll steps per 5min per IP
    # Each ticket is a 60s WebSocket handshake credential; a client needs one
    # per (re)connect, not one per message. 30/min covers reconnect storms
    # without turning this into a ticket-minting service.
    "ws_ticket": (30, 60),
    # SEC-06: refresh and logout were unlimited, so a stolen refresh cookie
    # could be replayed in a tight loop and a scripted logout could churn the
    # revocation store. One refresh per few seconds is plenty for a browser.
    "refresh": (30, 60),
    "logout": (10, 60),
}

_limiter = get_rate_limiter()


async def _rate_limit_auth(request: Request, endpoint: str) -> None:
    """FastAPI dependency: rate-limit an auth endpoint by client IP.

    Uses the distributed (Redis) sliding window via ``allow_async`` so the
    limit holds across workers and restarts (AUTH-06). ``allow_async`` keeps
    its own in-memory fallback when Redis is unavailable.
    """
    client_ip = _get_client_ip(request)
    key = f"auth:{endpoint}:{client_ip}"
    max_calls, window_seconds = _AUTH_LIMITS[endpoint]
    allowed, _remaining = await _limiter.allow_async(
        key, max_calls=max_calls, window_seconds=float(window_seconds)
    )
    if not allowed:
        logger.warning("Auth rate limit hit: %s from %s", endpoint, client_ip)
        raise HTTPException(
            status_code=429,
            detail="Too many attempts. Please try again later.",
            headers={"Retry-After": str(max(1, window_seconds))},
        )


async def login_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "login")


async def mfa_login_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "mfa_login")


async def mfa_setup_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "mfa_setup")


async def mfa_confirm_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "mfa_confirm")


async def mfa_disable_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "mfa_disable")


async def mfa_regenerate_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "mfa_regenerate")


async def mfa_enroll_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "mfa_enroll")


async def register_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "register")


async def change_password_rate_limit(request: Request) -> None:
    await _rate_limit_auth(request, "change_password")


def _set_refresh_cookie(response: Response, refresh_token: str) -> None:
    """Persist the refresh token in an httpOnly cookie (XSS-safe).

    The token stays out of JavaScript (HttpOnly), travels only over HTTPS
    in production (Secure), and is scoped to the API's own origin
    (SameSite=Lax) so CSRF against /auth/refresh is not possible from other
    sites. Insecure in dev (http://localhost) by default — flip
    ``AUTH_COOKIE_SECURE=true`` behind TLS.

    Deployment note: because refresh is cookie-only and the cookie is
    SameSite=Lax, the frontend and API must be served from the same site
    (same registrable domain) in production. If they are ever split across
    sites, switch this cookie to ``SameSite=None; Secure`` instead.
    """
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=refresh_token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=cast(Literal["lax", "strict", "none"], settings.auth_cookie_samesite),
        domain=settings.auth_cookie_domain or None,
        max_age=settings.refresh_token_expire_days * 24 * 3600,
        path="/",
    )


def _clear_refresh_cookie(response: Response) -> None:
    """Expire the refresh cookie immediately (used on logout)."""
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path="/",
        domain=settings.auth_cookie_domain or None,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=cast(Literal["lax", "strict", "none"], settings.auth_cookie_samesite),
    )


def _refresh_token_from_cookie(request: Request) -> str:
    """Read the refresh token from the httpOnly cookie (XSS-safe).

    The token is never exposed to JavaScript (not returned in JSON bodies), so
    the cookie is the only transport. Clients that cannot manage cookies must
    use their own credential storage — the JSON body is intentionally ignored.
    """
    return request.cookies.get(settings.auth_cookie_name, "")


def _build_user_response(data: dict[str, Any]) -> UserResponse:
    return UserResponse(
        id=data["id"],
        username=data["username"],
        email=data["email"],
        full_name=data.get("full_name", ""),
        phone=data.get("phone", ""),
        roles=data.get("roles", ["viewer"]),
        is_active=data.get("is_active", True),
        is_verified=data.get("is_verified", False),
        last_login=data.get("last_login"),
        created_at=data.get("created_at"),
    )


def _google_redirect(path: str) -> RedirectResponse:
    response = RedirectResponse(path, status_code=303)
    google.clear_flow(response)
    return response


_QR_COOKIE = "mfa_provisioning"


def _set_provisioning_cookie(response: Response, ticket: str) -> None:
    response.set_cookie(
        _QR_COOKIE, ticket, max_age=300, httponly=True, secure=settings.auth_cookie_secure,
        samesite="strict", path=f"{settings.api_prefix}/auth/mfa/provisioning.png",
    )
    response.headers.update(google.NO_STORE)


@router.get("/mfa/provisioning.png", response_class=Response)
async def provisioning_image(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    image = await UserService(session).claim_provisioning_image(request.cookies.get(_QR_COOKIE, ""))
    response = Response(image, status_code=200 if image else 404, media_type="image/png", headers={
        **google.NO_STORE, "Cross-Origin-Resource-Policy": "same-origin",
    })
    response.delete_cookie(_QR_COOKIE, path=f"{settings.api_prefix}/auth/mfa/provisioning.png",
                           httponly=True, secure=settings.auth_cookie_secure, samesite="strict")
    return response


@router.get("/google/redirect", dependencies=[Depends(login_rate_limit)])
async def google_start(redirect: str = "/") -> RedirectResponse:
    if not google.configured():
        return _google_redirect("/auth/login?google=unavailable")
    url, flow = google.start(redirect)
    response = RedirectResponse(url, status_code=303)
    google.write_flow(response, "authorize", flow, 600)
    return response


@router.post("/google/link")
async def link_google(response: Response, user: dict = Depends(get_current_user)) -> dict:
    if not google.configured():
        raise HTTPException(503, "Google sign-in unavailable")
    url, flow = google.start("/settings/security", current_user_id(user))
    google.write_flow(response, "authorize", flow, 600)
    return {"url": url}


@router.get("/google/callback", dependencies=[Depends(login_rate_limit)])
async def google_callback(request: Request, code: str = "", state: str = "", error: str = "",
                          session: AsyncSession = Depends(get_session)) -> RedirectResponse:
    import secrets

    import httpx
    import jwt
    from sqlalchemy import func, select
    from sqlalchemy.exc import IntegrityError

    from core.ids import new_id
    from core.security import hash_password
    from models.user import UserModel

    flow = google.read_flow(request, "authorize")
    if not flow or not state.isascii() or not secrets.compare_digest(flow["state"], state):
        return _google_redirect("/auth/login?google=expired")
    if error or not code:
        return _google_redirect("/auth/login?google=cancelled")
    try:
        claims = await google.identity(code, flow)
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, TypeError, ValueError):
        return _google_redirect("/auth/login?google=failed")

    subject = claims["sub"]
    email = claims["email"].strip().lower()
    user = await session.scalar(select(UserModel).where(UserModel.google_subject == subject))
    if flow["link"]:
        target = await session.get(UserModel, flow["link"], with_for_update=True)
        if (not target or not target.is_active or target.email.lower() != email
                or target.google_subject not in (None, subject) or (user and user.id != target.id)):
            return _google_redirect("/settings/security?google=conflict")
        target.google_subject = subject
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            return _google_redirect("/settings/security?google=conflict")
        return _google_redirect("/settings/security?google=linked")
    if user is None:
        if await session.scalar(select(UserModel.id).where(func.lower(UserModel.email) == email).limit(1)):
            return _google_redirect("/auth/login?google=link")
        if not settings.registration_open:
            return _google_redirect("/auth/login?google=closed")
        user = UserModel(id=new_id("usr"), username=new_id("google"), google_subject=subject,
                         email=email, full_name=(claims.get("name") or "")[:100], roles="user",
                         hashed_password=hash_password(secrets.token_urlsafe(32)), is_active=True, is_verified=True)
        session.add(user)
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            user = await session.scalar(select(UserModel).where(UserModel.google_subject == subject))
            if user is None:
                return _google_redirect("/auth/login?google=link")

    service = UserService(session)
    result = await service.after_primary_login(user)
    if not result.success or not result.value:
        return _google_redirect("/auth/login?google=denied")
    data = result.value
    if data.get("mfa_required"):
        pending = {"next": flow["next"], "method": data["method"], "token": data["mfa_token"]}
        response = RedirectResponse("/auth/login?google=mfa", status_code=303)
        if data.get("enrollment_required"):
            enrollment = await service.begin_verified_enrollment(user)
            if not enrollment.success or not enrollment.value:
                return _google_redirect("/auth/login?google=denied")
            pending.update(token=enrollment.value["mfa_token"], enrollment=True)
            _set_provisioning_cookie(response, enrollment.value["qr_ticket"])
        google.write_flow(response, "challenge", pending, 300)
        return response
    response = _google_redirect(flow["next"])
    _set_refresh_cookie(response, data["refresh_token"])
    return response


@router.get("/google/challenge")
async def google_challenge(request: Request, response: Response) -> dict:
    pending = google.read_flow(request, "challenge")
    response.headers.update(google.NO_STORE)
    return {"method": pending.get("method"), "enrollment": bool(pending.get("enrollment"))}


@router.post("/google/challenge", dependencies=[Depends(mfa_login_rate_limit)])
async def finish_google_login(request: Request, response: Response, body: MFAVerifyRequest | GoogleMFARecoveryRequest,
                              session: AsyncSession = Depends(get_session)) -> dict:
    pending = google.read_flow(request, "challenge")
    google.clear_flow(response)
    if not pending:
        return {"next": "/auth/login?google=expired"}
    service = UserService(session)
    if isinstance(body, GoogleMFARecoveryRequest):
        if pending.get("enrollment"):
            return {"next": "/auth/login?google=invalid_code"}
        result = await service.login_with_recovery_code(pending["token"], body.recovery_code)
    elif pending.get("enrollment"):
        result = await service.finish_enrollment(pending["token"], body.code)
    else:
        result = await service.login_with_mfa(pending["token"], body.code)
    if not result.success or not result.value:
        return {"next": "/auth/login?google=invalid_code"}
    _set_refresh_cookie(response, result.value["refresh_token"])
    if pending.get("enrollment"):
        return {"next": pending["next"], "recovery_codes": result.value["recovery_codes"]}
    return {"next": pending["next"]}


@router.post("/register")
async def register(
    req: RegisterRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(register_rate_limit),
) -> ApiResponse[Any]:
    if not settings.registration_open:
        raise HTTPException(
            status_code=403,
            detail="Registration is currently closed. Contact your administrator.",
        )
    svc = UserService(session)
    result = await svc.register(
        req.username, req.email, req.password.get_secret_value(), req.full_name, req.phone
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    assert result.value is not None
    _set_refresh_cookie(response, result.value["refresh_token"])
    return ApiResponse(
        success=True,
        data={
            "user": _build_user_response(result.value["user"]),
            "access_token": result.value["access_token"],
        },
    )


@router.post("/login")
async def login(
    req: LoginRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(login_rate_limit),
) -> ApiResponse[Any]:
    svc = UserService(session)
    result = await svc.login(req.username, req.password.get_secret_value())
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    data = result.value
    assert data is not None
    # MFA-protected account → return mfa_required + short-lived mfa_token
    if data.get("mfa_required"):
        # AUTH-16: forward method + enrollment_required — the service computes
        # both (totp/email/telegram; enforced-enrollment flag) and the UI
        # needs them to render the right second step.
        return ApiResponse(
            success=True,
            data={
                "mfa_required": True,
                "mfa_token": data["mfa_token"],
                "method": data.get("method"),
                "enrollment_required": bool(data.get("enrollment_required")),
                "user": data["user"],
            },
        )
    _set_refresh_cookie(response, data["refresh_token"])
    return ApiResponse(
        success=True,
        data={
            "user": _build_user_response(data["user"]),
            "access_token": data["access_token"],
        },
    )


@router.post("/mfa/login")
async def mfa_login(
    req: MFALoginRequest | MFARecoveryRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_login_rate_limit),
) -> ApiResponse[Any]:
    """Complete a two-factor login: verify the code and issue tokens.

    Accepts either an authenticator/OTP code (``MFALoginRequest``) or a
    single-use recovery code (``MFARecoveryRequest`` — AUTH-08: the password
    flow previously had no recovery path, locking out users who lost their
    authenticator).
    """
    svc = UserService(session)
    if isinstance(req, MFARecoveryRequest):
        result = await svc.login_with_recovery_code(req.mfa_token, req.recovery_code)
    else:
        result = await svc.login_with_mfa(req.mfa_token, req.code)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    data = result.value
    assert data is not None
    _set_refresh_cookie(response, data["refresh_token"])
    return ApiResponse(
        success=True,
        data={
            "user": _build_user_response(data["user"]),
            "access_token": data["access_token"],
        },
    )


@router.post("/refresh")
async def refresh(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    await _rate_limit_auth(request, "refresh")
    svc = UserService(session)
    token = _refresh_token_from_cookie(request)
    if not token:
        return JSONResponse(
            status_code=401,
            content=ApiResponse(success=False, error={"message": "No refresh token provided"}).model_dump(mode="json"),
        )  # type: ignore[return-value]
    result = await svc.refresh_token(token)
    if not result.success:
        # AUTH-22: an evaluated rejection (expired/revoked/rotated away) is a
        # definitively dead session. The frontend terminates only on 4xx — a
        # 200+success=false left it refreshing every 15s forever while every
        # protected call 401'd. Missing-cookie already returns 401 above.
        return JSONResponse(
            status_code=401,
            content=ApiResponse(success=False, error={"message": result.error}).model_dump(mode="json"),
        )  # type: ignore[return-value]
    assert result.value is not None
    _set_refresh_cookie(response, result.value["refresh_token"])
    # Rotate the access token and return the user profile so the frontend can
    # restore the full session from the httpOnly refresh cookie. The refresh
    # token itself stays cookie-only — it is never included in JSON bodies.
    data = {"access_token": result.value["access_token"]}
    if result.value.get("user"):
        data["user"] = _build_user_response(result.value["user"]).model_dump()
    return ApiResponse(success=True, data=data)


@router.get("/me")
async def get_me(
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    svc = UserService(session)
    result = await svc.get_profile(current_user["sub"])
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    assert result.value is not None
    return ApiResponse(success=True, data=_build_user_response(result.value))


@router.put("/profile")
async def update_profile(
    req: UpdateProfileRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    svc = UserService(session)
    result = await svc.update_profile(
        current_user["sub"],
        req.full_name,
        req.phone,
        req.email,
        current_password=req.current_password,
        mfa_code=req.mfa_code,
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.get("/login-history")
async def login_history(
    limit: int = Query(20, ge=1, le=100),
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    """Return recent login history for the current user.

    Requires a login_history table. Falls back to returning last_login from the user record.
    """
    svc = UserService(session)
    result = await svc.get_login_history(current_user["sub"], limit=limit)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.post("/forgot-password")
async def forgot_password(
    req: ForgotPasswordRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(register_rate_limit),
) -> ApiResponse[Any]:
    svc = UserService(session)
    result = await svc.request_password_reset(req.account)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value, message="Reset code sent if account exists")


@router.post("/reset-password")
async def reset_password(
    req: ResetPasswordRequest,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(register_rate_limit),
) -> ApiResponse[Any]:
    svc = UserService(session)
    result = await svc.reset_password(req.account, req.code, req.new_password)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, message="Password has been reset. Please login.")


@router.post("/change-password")
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    current_user: dict[str, Any] = Depends(get_current_user),
    authorization: str = Header(""),
    session: AsyncSession = Depends(get_session),
    _: None = Depends(change_password_rate_limit),
) -> ApiResponse[Any]:
    # SEC-07: a password change is only meaningful if every older session can
    # be revoked. Refuse while the revocation store is down instead of leaving
    # the old access tokens valid for the rest of their lifetime.
    from core.cache import get_cache

    if not get_cache().is_connected:
        raise HTTPException(
            status_code=503,
            detail="Session store unavailable — try again shortly",
        )

    svc = UserService(session)
    result = await svc.change_password(current_user["sub"], req.current_password, req.new_password)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    # End every session of this user: the jti blacklist only covers the token
    # presented here, while other devices hold their own tokens (SEC-07).
    from core.security.tokens import revoke_user_access_tokens

    if not await revoke_user_access_tokens(current_user.get("sub")):
        logger.error(
            "Password changed for %s but user-wide revocation failed — old "
            "sessions stay valid until their tokens expire (SEC-07)",
            current_user.get("sub"),
        )
    # Also revoke the exact token used for this request (defence in depth).
    token = ""
    parts = authorization.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1]
    if token:
        try:
            from core.security.tokens import revoke_access_token

            await revoke_access_token(token)
        except Exception:
            logger.debug("Failed to revoke token after password change", exc_info=True)
    return ApiResponse(success=True, message="Password changed successfully. Please login again.")


@router.post("/ws-ticket", summary="Single-use ticket for a WebSocket handshake")
async def create_websocket_ticket(
    request: Request,
    response: Response,
    user: dict[str, Any] = Depends(get_current_user),
) -> ApiResponse[dict[str, Any]]:
    """Trade the access token for a single-use WebSocket ticket (audit FE-06).

    Browsers cannot attach an ``Authorization`` header to a WebSocket
    handshake, and embedding the long-lived access token in the socket URL
    leaks it into proxy/access logs and browser history. The client asks for a
    ticket over authenticated HTTP and presents only the ticket.

    The ticket is stored in Redis (SHA-256 of the value, never the value
    itself) for ``WS_TICKET_TTL_SECONDS`` and redeemed exactly once via
    ``GETDEL``. Deliberate trade-off: when Redis is unavailable no ticket can
    be minted (503) and the socket cannot be authenticated — an unverifiable
    handshake is rejected rather than accepted.
    """
    await _rate_limit_auth(request, "ws_ticket")

    from core.security.tokens import WS_TICKET_TTL_SECONDS, create_ws_ticket

    subject = str(user.get("sub") or user.get("id") or "")
    ticket = await create_ws_ticket(subject)
    if ticket is None:
        raise HTTPException(
            status_code=503, detail="WebSocket ticket store unavailable"
        )
    response.headers["Cache-Control"] = "no-store"
    return ApiResponse[dict[str, Any]](
        success=True,
        data={"ticket": ticket, "expires_in": WS_TICKET_TTL_SECONDS},
    )


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    authorization: str = Header(""),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    """Log out the current user.

    Revokes the access token (jti blacklist in Redis), clears the refresh
    cookie, and clears the server-side refresh token so it can no longer be
    used to mint new tokens.
    """
    await _rate_limit_auth(request, "logout")

    from sqlalchemy import select

    from models.user import UserModel

    # Logout must remain usable when the short-lived access token has expired.
    # In that case the refresh cookie is still enough to identify and revoke
    # the server-side session.
    token = ""
    parts = authorization.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1]

    access_user_id: str | None = None
    if token:
        try:
            from core.security.tokens import decode_access_token, revoke_access_token

            payload = decode_access_token(token)
            access_user_id = str(payload.get("sub") or "") or None
            await revoke_access_token(token)
        except Exception:
            logger.debug("Access token revocation failed during logout", exc_info=True)

    refresh_token = _refresh_token_from_cookie(request)
    refresh_user_id: str | None = None
    if refresh_token:
        try:
            from core.security.tokens import decode_refresh_token, revoke_refresh_token

            payload = decode_refresh_token(refresh_token)
            refresh_user_id = str(payload.get("sub") or "") or None
            # Blacklist the refresh token's jti immediately (AUTH-03): the DB
            # session row stops the refresh endpoint, but the WebSocket
            # handshake used to accept the raw token regardless of session
            # rows — logout must kill the credential everywhere.
            await revoke_refresh_token(refresh_token)
        except Exception:
            logger.debug("Refresh token could not be decoded during logout", exc_info=True)

    user_id = access_user_id or refresh_user_id
    try:
        if session is not None and user_id:
            result = await session.execute(select(UserModel).where(UserModel.id == user_id))
            user = result.scalar_one_or_none()
            if user and refresh_token:
                from services.user_service import UserService

                # Multi-session: revoke only the browser session that presented
                # this token — other devices/tabs keep working.
                await UserService(session).revoke_session(refresh_token)
                # Do not revoke a newer login from another browser: only clear the
                # refresh token that was actually presented by this session.
                if user.refresh_token == refresh_token:
                    user.refresh_token = None
                await session.flush()
    except Exception:
        # Cookie deletion is still useful when the database is temporarily
        # unavailable; the next login/refresh will establish a new session.
        logger.warning("Could not clear server-side refresh token during logout", exc_info=True)
    finally:
        _clear_refresh_cookie(response)
    return ApiResponse(success=True, message="Logged out successfully")


# ── MFA / TOTP endpoints ─────────────────────────────────────────────────────────────────────────────────────────────────────────────

@router.get("/mfa/status")
async def mfa_status(
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    """Return whether MFA is enabled for the current user."""
    svc = UserService(session)
    result = await svc.mfa_status(current_user["sub"])
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    payload = result.value or {}
    status = MFAStatusResponse.for_status(
        enabled=bool(payload.get("enabled")),
        method=payload.get("method"),
        telegram_chat_id=payload.get("telegram_chat_id"),
    )
    return ApiResponse(success=True, data=status.model_dump())


@router.post("/mfa/setup")
async def mfa_setup(
    req: MFASetupRequest,
    response: Response,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_setup_rate_limit),
) -> ApiResponse[Any]:
    """Start MFA enrollment for the current user.

    - ``method=totp`` (default): sets a single-use provisioning cookie — the client
      shows the QR code and then calls ``/mfa/confirm`` with a code from the
      authenticator app.
    - ``method=email`` / ``method=telegram``: a 6-digit code is generated and
      delivered to the channel; ``/mfa/confirm`` verifies it.
    """
    svc = UserService(session)
    result = await svc.setup_mfa(
        current_user["sub"], req.password, method=req.method, telegram_chat_id=req.telegram_chat_id
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    data = dict(result.value or {})
    ticket = data.pop("qr_ticket", None)
    if ticket:
        _set_provisioning_cookie(response, ticket)
    return ApiResponse(success=True, data=data)


@router.post("/mfa/confirm")
async def mfa_confirm(
    req: MFAVerifyRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_confirm_rate_limit),
) -> ApiResponse[Any]:
    """Enable MFA once the user proves possession of the secret via a code."""
    svc = UserService(session)
    result = await svc.confirm_mfa(current_user["sub"], req.code)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.post("/mfa/disable")
async def mfa_disable(
    req: MFADisableRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_disable_rate_limit),
) -> ApiResponse[Any]:
    """Disable MFA.

    - TOTP: requires password + a valid authenticator code.
    - email/Telegram: first call with ``send_code=true`` delivers a fresh
      code; the second call submits that code to complete the disable.
    """
    svc = UserService(session)
    result = await svc.disable_mfa(
        current_user["sub"], req.password, req.code, send_new_code=req.send_code
    )
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.post("/mfa/recovery/regenerate")
async def mfa_regenerate_recovery(
    req: MFARegenerateRecoveryRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_regenerate_rate_limit),
) -> ApiResponse[Any]:
    """Replace the recovery-code set (AUTH-08).

    Requires the current password and an enabled MFA. Returns the fresh set
    once — only SHA-256 digests are persisted, and the previous set is
    invalidated atomically.
    """
    svc = UserService(session)
    result = await svc.regenerate_recovery_codes(current_user["sub"], req.password)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


# ── Enforced MFA enrollment (AUTH-07) ───────────────────────────────────────
# For accounts whose role mandates MFA but that have not enrolled yet: the
# password login returns a single-use mfa_token instead of tokens, and these
# two endpoints complete the enrollment before any session exists. Both were
# service-only (start_enrollment / finish_enrollment) until now — the password
# flow dead-ended and the policy was unusable.

@router.post("/mfa/enroll/start")
async def mfa_enroll_start(
    req: MFAEnrollStartRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_enroll_rate_limit),
) -> ApiResponse[Any]:
    """Begin enforced TOTP enrollment: consumes the pending mfa_token and the
    password, then permits one private provisioning image request
    (plus a fresh mfa_token for the finish step)."""
    svc = UserService(session)
    result = await svc.start_enrollment(req.mfa_token, req.password)
    if not result.success or not result.value:
        return ApiResponse(success=False, error={"message": result.error})
    data = result.value
    ticket = data.get("qr_ticket")
    if not isinstance(ticket, str) or not ticket:
        # A successful service result without a one-time provisioning ticket
        # cannot be completed safely.  Do not issue a token that has no usable
        # provisioning path and do not expose the TOTP secret in the response.
        return ApiResponse(success=False, error={"message": "MFA provisioning is temporarily unavailable"})
    _set_provisioning_cookie(response, ticket)
    return ApiResponse(success=True, data={
        "method": data.get("method"),
        "mfa_token": data.get("mfa_token"),
    })


@router.post("/mfa/enroll/finish")
async def mfa_enroll_finish(
    req: MFAEnrollFinishRequest,
    response: Response,
    session: AsyncSession = Depends(get_session),
    _: None = Depends(mfa_enroll_rate_limit),
) -> ApiResponse[Any]:
    """Finish enforced enrollment: proves possession of the secret, enables
    MFA, issues the first recovery-code set and completes the blocked login
    (tokens + cookie)."""
    svc = UserService(session)
    result = await svc.finish_enrollment(req.mfa_token, req.code)
    if not result.success or not result.value:
        return ApiResponse(success=False, error={"message": result.error})
    data = result.value
    _set_refresh_cookie(response, data["refresh_token"])
    return ApiResponse(success=True, data={
        "user": _build_user_response(data["user"]),
        "access_token": data["access_token"],
        "recovery_codes": data.get("recovery_codes") or [],
    })


# ── Admin endpoints ────────────────────────────────────────────────────────────────────────────────────────────────────────────────

@router.get("/users")
async def list_users(
    page: int = 1,
    page_size: int = 50,
    _: dict[str, Any] = Depends(require_roles("admin")),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    svc = UserService(session)
    result = await svc.list_users(page=page, page_size=page_size)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.put("/users/{user_id}/role")
async def update_user_role(
    user_id: str,
    role: str = Query(..., description="New role: admin, analyst, user, viewer"),
    current_user: dict[str, Any] = Depends(require_roles("admin")),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    # Prevent admin from changing their own role
    if current_user["sub"] == user_id:
        return ApiResponse(success=False, error={"message": "Cannot change your own role"})
    svc = UserService(session)
    result = await svc.update_user_role(user_id, role)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)


@router.put("/users/{user_id}/toggle-status")
async def toggle_user_status(
    user_id: str,
    current_user: dict[str, Any] = Depends(require_roles("admin")),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[Any]:
    # Prevent admin from disabling their own account
    if current_user["sub"] == user_id:
        return ApiResponse(success=False, error={"message": "Cannot disable your own account"})
    svc = UserService(session)
    result = await svc.toggle_user_status(user_id)
    if not result.success:
        return ApiResponse(success=False, error={"message": result.error})
    return ApiResponse(success=True, data=result.value)
