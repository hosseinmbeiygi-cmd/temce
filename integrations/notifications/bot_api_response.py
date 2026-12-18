"""Validate Telegram-compatible Bot API acknowledgements and retry safety."""
from __future__ import annotations

import httpx

RETRYABLE = "delivery_retryable"
REJECTED = "delivery_rejected"
UNCERTAIN = "delivery_uncertain"


class BotApiResponseError(ValueError):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def bot_api_error_code(exc: Exception) -> str:
    """Transport failures that could occur after submission must not auto-retry."""
    if isinstance(exc, BotApiResponseError):
        return exc.code
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return RETRYABLE
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in (425, 429):
            return RETRYABLE
        if 400 <= status < 500 and status != 408:
            return REJECTED
    # Read/write timeout, connection loss, 5xx gateway, unknown exceptions:
    # without provider confirmation, the request might already have succeeded.
    return UNCERTAIN


def require_bot_api_acceptance(response: httpx.Response) -> None:
    """Transport success is not provider acceptance or proof the user saw it."""
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        raise BotApiResponseError("provider returned a non-JSON acknowledgement", UNCERTAIN) from None
    if isinstance(payload, dict) and payload.get("ok") is True:
        return
    if isinstance(payload, dict) and payload.get("ok") is False:
        code = payload.get("error_code")
        if type(code) is int and 0 <= code <= 99999:
            policy = RETRYABLE if code in (425, 429) or 500 <= code < 600 else REJECTED
            raise BotApiResponseError(f"provider rejected the message (code {code})", policy)
        raise BotApiResponseError("provider rejected the message", REJECTED)
    raise BotApiResponseError("provider response did not confirm acceptance", UNCERTAIN)
