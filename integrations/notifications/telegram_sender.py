from __future__ import annotations

import asyncio
import re

import httpx

from core.config import settings
from core.logging import get_logger
from core.result import Result
from integrations.notifications.bot_api_response import bot_api_error_code, require_bot_api_acceptance

logger = get_logger(__name__)

_TOKEN_RE = re.compile(r"(?:bot)?\d{5,}(?::|%3A)[A-Za-z0-9_-]+", re.IGNORECASE)


def redact_token(message: str, token: str = "") -> str:
    if token:
        message = message.replace(token, "<redacted>").replace(token.replace(":", "%3A"), "<redacted>")
    return _TOKEN_RE.sub("<redacted>", message)


def _redact_token(message: str) -> str:
    return redact_token(message, getattr(settings, "telegram_bot_token", "") or "")


class TelegramSender:
    def __init__(self, bot_token: str = "", chat_id: str = ""):
        self._token = bot_token or getattr(settings, "telegram_bot_token", "")
        self._chat_id = chat_id or getattr(settings, "telegram_chat_id", "")

    async def send(self, message: str, parse_mode: str = "HTML") -> Result[bool]:
        if not self._token or not self._chat_id:
            return Result.fail("Telegram bot token or chat ID not configured")
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {"chat_id": self._chat_id, "text": message, "parse_mode": parse_mode}
        async with httpx.AsyncClient(timeout=15.0) as client:
            try:
                resp = await client.post(url, json=payload)
                require_bot_api_acceptance(resp)
                logger.info("Telegram accepted the message")
                return Result.ok(True)
            except Exception as e:
                # httpx puts the request URL — which embeds the bot token — in the
                # error text; never log or return it verbatim.
                safe = redact_token(str(e), self._token)
                logger.error("Failed to send Telegram message: %s", safe)
                return Result.fail(safe, code=bot_api_error_code(e))

    async def send_photo(self, photo_url: str, caption: str = "") -> Result[bool]:
        if not self._token or not self._chat_id:
            return Result.fail("Telegram bot token or chat ID not configured")
        url = f"https://api.telegram.org/bot{self._token}/sendPhoto"
        payload = {"chat_id": self._chat_id, "photo": photo_url, "caption": caption}
        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                resp = await client.post(url, json=payload)
                require_bot_api_acceptance(resp)
                return Result.ok(True)
            except Exception as e:
                return Result.fail(redact_token(str(e), self._token))

    async def send_document(self, document_path: str, caption: str = "") -> Result[bool]:
        if not self._token or not self._chat_id:
            return Result.fail("Telegram bot token or chat ID not configured")
        from core.paths import validate_safe_path
        safe_path = validate_safe_path(document_path)
        url = f"https://api.telegram.org/bot{self._token}/sendDocument"
        data = {"chat_id": self._chat_id, "caption": caption}
        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                content = await asyncio.to_thread(safe_path.read_bytes)
                files = {"document": (safe_path.name, content)}
                resp = await client.post(url, data=data, files=files)
                require_bot_api_acceptance(resp)
                return Result.ok(True)
            except Exception as e:
                return Result.fail(redact_token(str(e), self._token))
