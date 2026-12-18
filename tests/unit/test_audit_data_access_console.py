from __future__ import annotations

from types import SimpleNamespace

import scripts.audit_data_access as audit_data_access


def test_console_configuration_requests_utf8_for_windows_streams(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def _reconfigure(*, encoding: str, errors: str) -> None:
        calls.append((encoding, errors))

    stdout = SimpleNamespace(reconfigure=_reconfigure)
    stderr = SimpleNamespace(reconfigure=_reconfigure)
    monkeypatch.setattr(audit_data_access.sys, "stdout", stdout)
    monkeypatch.setattr(audit_data_access.sys, "stderr", stderr)

    audit_data_access.configure_console_encoding()

    assert calls == [("utf-8", "replace"), ("utf-8", "replace")]


def test_api_forwards_bounded_timeout_to_http_client(monkeypatch) -> None:
    calls: list[float] = []

    class _Response:
        def read(self) -> bytes:
            return b'{"success": true, "data": []}'

    def _urlopen(_request, *, timeout: float, context) -> _Response:
        calls.append(timeout)
        return _Response()

    monkeypatch.setattr(audit_data_access.urllib.request, "urlopen", _urlopen)

    result = audit_data_access.test_api("http://127.0.0.1:8000/health", timeout=0.25)

    assert result == (True, True, 0)
    assert calls == [0.25]
