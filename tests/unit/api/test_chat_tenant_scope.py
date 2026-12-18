from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.api.endpoints import chat as chat_endpoint
from services.chat.chat_engine import ChatEngine
from services.chat.learning_engine import LearningEngine
from services.chat.personalizer import ProfileStore


def test_persistent_chat_profile_isolated_by_tenant(tmp_path) -> None:
    path = str(tmp_path / "profiles.json")
    tenant_a = ProfileStore(storage_path=path, tenant_id="tenant-a")
    tenant_b = ProfileStore(storage_path=path, tenant_id="tenant-b")

    tenant_a.update_favorite_symbols("same-user", "فولاد")

    assert tenant_a.get_favorite_symbols("same-user") == ["فولاد"]
    assert tenant_b.get_favorite_symbols("same-user") == []


def test_persistent_chat_feedback_isolated_by_tenant(tmp_path) -> None:
    path = str(tmp_path / "learning.json")
    tenant_a = LearningEngine(storage_path=path, tenant_id="tenant-a")
    tenant_b = LearningEngine(storage_path=path, tenant_id="tenant-b")

    tenant_a.record_feedback(
        user_id="same-user",
        query="q",
        response="a",
        rating=5,
    )

    assert tenant_a.get_user_preference("same-user", "missing") is None
    tenant_b.record_feedback(
        user_id="same-user",
        query="q2",
        response="b",
        rating=1,
    )

    rows = tenant_b._data["feedback"]
    assert rows[-1]["tenant_id"] == "tenant-b"
    assert rows[-1]["user_id"] == "same-user"
    assert {row["tenant_id"] for row in tenant_a._data["feedback"]} == {"tenant-a"}


def test_persistent_chat_learning_stats_do_not_cross_tenants(tmp_path) -> None:
    path = str(tmp_path / "learning.json")
    tenant_a = LearningEngine(storage_path=path, tenant_id="tenant-a")

    tenant_a.record_successful_intent("private query", "private_intent")
    tenant_a.record_successful_filter("private filter", 7)

    # Load from the persisted file after tenant A has written its data.  A
    # tenant-B instance must fail closed instead of treating legacy/global
    # aggregates as shared reference data.
    tenant_b = LearningEngine(storage_path=path, tenant_id="tenant-b")

    assert tenant_b.get_effective_intent_patterns(min_uses=1) == []
    assert tenant_b.get_popular_filters() == []
    assert tenant_b.get_stats()["intent_patterns_learned"] == 0
    assert tenant_b.get_stats()["successful_filters"] == 0

    tenant_b.record_successful_intent("own query", "own_intent")
    tenant_b.record_successful_filter("own filter", 3)
    assert tenant_b.get_effective_intent_patterns(min_uses=1) == [("own query", "own_intent")]
    assert tenant_b.get_popular_filters()[0]["filter"] == "own filter"


def test_chat_engine_passes_tenant_to_stateful_components(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class _Profiles:
        def __init__(self, **kwargs):
            seen["profile_tenant"] = kwargs.get("tenant_id")

    class _Learning:
        def __init__(self, **kwargs):
            seen["learning_tenant"] = kwargs.get("tenant_id")

    monkeypatch.setattr("services.chat.chat_engine.ProfileStore", _Profiles)
    monkeypatch.setattr("services.chat.chat_engine.LearningEngine", _Learning)

    ChatEngine(tenant_id="tenant-a")

    assert seen == {"profile_tenant": "tenant-a", "learning_tenant": "tenant-a"}


@pytest.mark.asyncio
async def test_chat_engine_dependency_propagates_trusted_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    class _Unified:
        def __init__(self, **kwargs):
            seen["assistant_tenant"] = kwargs.get("tenant_id")

    class _Engine:
        def __init__(self, **kwargs):
            seen["engine_tenant"] = kwargs.get("tenant_id")

    monkeypatch.setattr("services.unified_assistant_service.UnifiedAssistantService", _Unified)
    monkeypatch.setattr(chat_endpoint, "ChatEngine", _Engine)

    result = await chat_endpoint.get_chat_engine(
        market_service=object(),
        brsapi=object(),
        news_service=object(),
        watchlist_service=object(),
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert isinstance(result, _Engine)
    assert seen == {"assistant_tenant": "tenant-a", "engine_tenant": "tenant-a"}


@pytest.mark.asyncio
async def test_feedback_uses_request_engine_when_global_engine_is_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Learning:
        def __init__(self) -> None:
            self.tenant_ids: list[str | None] = []

        def record_feedback(self, *, user_id: str, tenant_id: str | None = None, **_kwargs) -> None:
            self.tenant_ids.append(tenant_id)

    class _Engine:
        def __init__(self) -> None:
            self._learning = _Learning()

    stale = _Engine()
    current = _Engine()
    monkeypatch.setattr(chat_endpoint, "_engine", stale)

    await chat_endpoint.chat_feedback(
        query="q",
        response_text="a",
        current_user={"sub": "same-user"},
        engine=current,
        context=SimpleNamespace(tenant_id="tenant-a"),
    )

    assert stale._learning.tenant_ids == []
    assert current._learning.tenant_ids == ["tenant-a"]
