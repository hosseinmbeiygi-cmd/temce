"""Provider-neutral AI contracts used by the local assistant and future APIs."""

from services.ai.provider import (
    AiCompletion,
    AiProvider,
    ExternalAiProvider,
    LocalAiProvider,
    build_ai_provider,
)

__all__ = [
    "AiCompletion",
    "AiProvider",
    "ExternalAiProvider",
    "LocalAiProvider",
    "build_ai_provider",
]
