"""Local-first AI provider contract.

The local provider is deterministic and never performs network I/O.  A future
provider can implement the same protocol after its contract, credential, and
privacy policy are approved; selecting it is explicit via environment
variables and fails closed when configuration is incomplete.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class AiCompletion:
    text: str
    provider: str
    model: str
    network_used: bool


class AiProvider(Protocol):
    name: str

    async def complete(self, prompt: str, *, context: dict[str, Any] | None = None) -> AiCompletion:
        ...


class LocalAiProvider:
    name = "local"

    async def complete(self, prompt: str, *, context: dict[str, Any] | None = None) -> AiCompletion:
        prompt = prompt.strip()
        if not prompt:
            text = "برای تحلیل، نماد یا پرسش خود را وارد کنید."
        elif any(word in prompt for word in ("طلا", "سکه", "نقره")):
            text = "این پاسخ در حالت محلی تولید شد؛ پیش از تصمیم، دادهٔ تأییدشده، تازگی منبع و ریسک را بررسی کنید."
        elif any(word in prompt for word in ("آپشن", "اختیار", "option")):
            text = "برای آپشن، سررسید، قیمت اعمال، bid/ask، نقدشوندگی، نوسان ضمنی و دقت خارج‌ازنمونه باید تأیید شوند."
        else:
            text = "حالت AI محلی فعال است؛ برای اتصال به مدل بیرونی، provider و API واقعی را بعداً تنظیم کنید."
        return AiCompletion(text=text, provider=self.name, model="rules-fa-v1", network_used=False)


class ExternalAiProvider:
    name = "external"

    def __init__(self, *, endpoint: str, api_key: str, model: str = "") -> None:
        if not endpoint.strip() or not api_key.strip():
            raise ValueError("endpoint و API key (AI_API_ENDPOINT/AI_API_KEY) برای provider خارجی لازم است")
        self.endpoint = endpoint.strip()
        self.api_key = api_key
        self.model = model.strip() or "provider-default"

    async def complete(self, prompt: str, *, context: dict[str, Any] | None = None) -> AiCompletion:
        raise RuntimeError("provider خارجی تا تأیید قرارداد API و حریم خصوصی فعال نشده است")


def build_ai_provider() -> AiProvider:
    selected = os.getenv("AI_PROVIDER", "local").strip().lower()
    if selected in {"", "local", "rules"}:
        return LocalAiProvider()
    if selected in {"http", "external"}:
        return ExternalAiProvider(
            endpoint=os.getenv("AI_API_ENDPOINT", ""),
            api_key=os.getenv("AI_API_KEY", ""),
            model=os.getenv("AI_MODEL", ""),
        )
    raise ValueError(f"AI_PROVIDER نامعتبر است: {selected}")
