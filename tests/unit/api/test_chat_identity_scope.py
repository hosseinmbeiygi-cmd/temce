import ast
from pathlib import Path

import pytest

from apps.api.endpoints import chat as chat_endpoint
from apps.api.endpoints.chat import ChatRequest

CHAT_FILE = Path(__file__).resolve().parents[3] / "apps" / "api" / "endpoints" / "chat.py"


class _Learning:
    def __init__(self) -> None:
        self.user_ids: list[str] = []

    def record_feedback(self, *, user_id: str, **_kwargs: object) -> None:
        self.user_ids.append(user_id)

    def get_stats(self) -> dict[str, int]:
        return {}


class _Engine:
    def __init__(self) -> None:
        self._learning = _Learning()
        self.processed_user_id: str | None = None

    async def process(self, *, user_id: str, message: str) -> dict[str, object]:
        self.processed_user_id = user_id
        return {"text": message}


@pytest.mark.asyncio
async def test_chat_uses_authenticated_subject_instead_of_request_user_id() -> None:
    body = ChatRequest.model_validate({"message": "hello", "user_id": "attacker"})
    engine = _Engine()

    await chat_endpoint.chat(body, {"sub": "user-1"}, engine)

    assert not hasattr(body, "user_id")
    assert engine.processed_user_id == "user-1"


@pytest.mark.asyncio
async def test_chat_feedback_is_recorded_for_authenticated_subject(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = _Engine()
    monkeypatch.setattr(chat_endpoint, "_engine", engine)

    await chat_endpoint.chat_feedback(
        query="q",
        response_text="a",
        current_user={"sub": "user-2"},
    )

    assert engine._learning.user_ids == ["user-2"]


@pytest.mark.asyncio
async def test_chat_stats_uses_request_scoped_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    stale = _Engine()
    current = _Engine()
    monkeypatch.setattr(chat_endpoint, "_engine", stale)

    response = await chat_endpoint.chat_stats(engine=current)

    assert response.success is True
    assert response.data == {}


def test_chat_stats_is_admin_only() -> None:
    """Aggregate learning telemetry must not be visible to regular users."""
    tree = ast.parse(CHAT_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef) or node.name != "chat_stats":
            continue
        for decorator in node.decorator_list:
            if not (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr == "get"
            ):
                continue
            dependencies = next(
                (kw.value for kw in decorator.keywords if kw.arg == "dependencies"),
                None,
            )
            assert isinstance(dependencies, ast.List)
            assert any(
                isinstance(dep, ast.Call)
                and isinstance(dep.func, ast.Name)
                and dep.func.id == "Depends"
                and dep.args
                and isinstance(dep.args[0], ast.Call)
                and isinstance(dep.args[0].func, ast.Name)
                and dep.args[0].func.id == "require_roles"
                and any(
                    isinstance(arg, ast.Constant) and arg.value == "admin"
                    for arg in dep.args[0].args
                )
                for dep in dependencies.elts
            )
            return
    raise AssertionError("chat_stats route was not found")
