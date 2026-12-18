"""Browser-bound authorization-code flow for the Google web OAuth client."""
import asyncio
import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import Request, Response

from core.config import settings

COOKIE = "google_flow"
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_keys = jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs", timeout=5)


def configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret.get_secret_value() and settings.google_redirect_uri)


def local_path(path: str) -> str:
    if len(path) > 600 or not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/"
    if any(ord(c) <= 32 or ord(c) == 127 for c in path):
        return "/"
    return path


def write_flow(response: Response, purpose: str, data: dict, ttl: int) -> None:
    # A separate signing key and audience keep flow cookies isolated from API tokens.
    key = hashlib.sha256(("google-flow:" + settings.google_client_secret.get_secret_value()).encode()).digest()
    token = jwt.encode({**data, "aud": purpose, "exp": int(time.time()) + ttl}, key, algorithm="HS256")
    response.set_cookie(COOKIE, token, max_age=ttl, httponly=True, secure=settings.auth_cookie_secure,
                        samesite="lax", path=f"{settings.api_prefix}/auth/google")
    response.headers.update(NO_STORE)


def read_flow(request: Request, purpose: str) -> dict:
    if not configured():
        return {}
    key = hashlib.sha256(("google-flow:" + settings.google_client_secret.get_secret_value()).encode()).digest()
    try:
        return jwt.decode(request.cookies.get(COOKIE, ""), key, algorithms=["HS256"], audience=purpose)
    except jwt.InvalidTokenError:
        return {}


def clear_flow(response: Response) -> None:
    response.delete_cookie(COOKIE, path=f"{settings.api_prefix}/auth/google", httponly=True,
                           secure=settings.auth_cookie_secure, samesite="lax")
    response.headers.update(NO_STORE)


def start(destination: str, link_user: str = "") -> tuple[str, dict]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    params = {"client_id": settings.google_client_id, "redirect_uri": settings.google_redirect_uri,
              "scope": "openid email profile", "response_type": "code", "state": state, "nonce": nonce,
              "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"}
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), {
        "state": state, "nonce": nonce, "verifier": verifier, "next": local_path(destination), "link": link_user,
    }


async def identity(code: str, flow: dict) -> dict:
    async with httpx.AsyncClient(timeout=8) as client:
        response = await client.post("https://oauth2.googleapis.com/token", data={
            "grant_type": "authorization_code", "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret.get_secret_value(),
            "redirect_uri": settings.google_redirect_uri, "code": code, "code_verifier": flow["verifier"],
        })
        response.raise_for_status()
        token = response.json()["id_token"]
    key = await asyncio.to_thread(_keys.get_signing_key_from_jwt, token)
    claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=settings.google_client_id,
                        issuer=["https://accounts.google.com", "accounts.google.com"],
                        options={"require": ["sub", "exp", "iat", "iss", "aud", "nonce", "email"]})
    if (claims["nonce"] != flow["nonce"] or claims.get("email_verified") is not True
            or claims.get("azp", settings.google_client_id) != settings.google_client_id
            or not 0 < len(claims["sub"]) <= 255 or not 0 < len(claims["email"]) <= 255):
        raise ValueError("Invalid Google identity")
    return claims
