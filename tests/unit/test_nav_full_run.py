from __future__ import annotations

from scripts import _nav_full_run


class _FakeStream:
    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def reconfigure(self, **kwargs: str) -> None:
        self.calls.append(kwargs)


def test_nav_runner_configures_utf8_output_for_persian_symbols(monkeypatch) -> None:
    stdout = _FakeStream()
    stderr = _FakeStream()
    monkeypatch.setattr(_nav_full_run.sys, "stdout", stdout)
    monkeypatch.setattr(_nav_full_run.sys, "stderr", stderr)

    _nav_full_run.configure_utf8_output()

    assert stdout.calls == [{"encoding": "utf-8", "errors": "replace"}]
    assert stderr.calls == [{"encoding": "utf-8", "errors": "replace"}]
