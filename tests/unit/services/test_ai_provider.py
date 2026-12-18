from __future__ import annotations

import pytest

from services.ai.provider import ExternalAiProvider, LocalAiProvider, build_ai_provider


@pytest.mark.asyncio
async def test_local_provider_answers_without_network():
    provider = LocalAiProvider()

    result = await provider.complete("قیمت طلا و ریسک آن چیست؟", context={"symbol": "IR_GOLD_18K"})

    assert result.provider == "local"
    assert result.network_used is False
    assert "دادهٔ تأییدشده" in result.text


def test_external_provider_is_not_constructible_without_real_configuration():
    with pytest.raises(ValueError, match="endpoint و API key"):
        ExternalAiProvider(endpoint="", api_key="")


def test_default_provider_is_local_and_external_is_opt_in(monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    assert build_ai_provider().name == "local"

    monkeypatch.setenv("AI_PROVIDER", "http")
    monkeypatch.delenv("AI_API_ENDPOINT", raising=False)
    monkeypatch.delenv("AI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="AI_API_ENDPOINT/AI_API_KEY"):
        build_ai_provider()
