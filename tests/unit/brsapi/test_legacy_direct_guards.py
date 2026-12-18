"""Static guardrails for historical scripts that call BrsApi directly."""

from importlib import import_module
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from brsapi.legacy_guard import (
    LegacyProviderDisabled,
    LegacyRequestBudget,
    LegacyRequestBudgetExhausted,
    require_live_enabled,
)
from brsapi.rate_limiter import DEFAULT_GLOBAL_DAILY_LIMIT

ROOT = Path(__file__).resolve().parents[3]

DIRECT_SCRIPT_EXPECTATIONS = {
    "collector.py": "guarded_get",
    "scripts/fetch_all_history.py": "guarded_get",
    "scripts/fetch_crypto_history.py": "guarded_get",
    "scripts/fetch_exchange_rate_data.py": "guarded_get",
    "scripts/fetch_codal_all.py": "guarded_get",
    "scripts/backtest_collector.py": "LegacyRequestBudget",
    "scripts/archive/codal_fetcher_legacy.py": "guarded_call",
    "scripts/archive_precious_metal_forecasts.py": "guarded_urlopen",
    "scripts/test_codal_api.py": "guarded_get",
}


@pytest.mark.parametrize("relative_path, marker", DIRECT_SCRIPT_EXPECTATIONS.items())
def test_direct_brsapi_script_has_explicit_guard(relative_path: str, marker: str) -> None:
    source = (ROOT / relative_path).read_text(encoding="utf-8")
    assert "require_live_enabled" in source, relative_path
    assert marker in source, relative_path


def test_legacy_guard_fails_closed_without_explicit_enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRSAPI_ENABLED", "false")
    monkeypatch.setenv("BRSAPI_API_KEY", "test-only")
    with pytest.raises(LegacyProviderDisabled, match="BRSAPI_ENABLED=true"):
        require_live_enabled()


def test_legacy_budget_rejects_over_provider_ceiling() -> None:
    with pytest.raises(ValueError):
        LegacyRequestBudget(DEFAULT_GLOBAL_DAILY_LIMIT + 1)


def test_legacy_budget_reserves_before_the_request() -> None:
    budget = LegacyRequestBudget(1)
    budget.reserve()
    with pytest.raises(LegacyRequestBudgetExhausted):
        budget.reserve()



@pytest.mark.parametrize(
    ("module_name", "name", "args"),
    [
        ("scripts.fetch_exchange_rate_data", "brsapi_get_history", ("USD",)),
        ("scripts.fetch_exchange_rate_data", "brsapi_get_currencies", ()),
        ("scripts.archive.codal_fetcher_legacy", "fetch_announcements", ("TEST",)),
        ("scripts.archive_precious_metal_forecasts", "_fetch_json", ("https://api.brsapi.ir/Market/Commodity.php",)),
    ],
)
def test_legacy_script_transport_never_called_while_disabled(monkeypatch, module_name, name, args):
    from brsapi import legacy_guard

    monkeypatch.setenv("BRSAPI_ENABLED", "false")
    monkeypatch.setenv("BRSAPI_API_KEY", "fixture-only")
    never = MagicMock(side_effect=AssertionError("network call in offline test"))
    monkeypatch.setattr(legacy_guard.requests, "get", never)
    monkeypatch.setattr(legacy_guard.requests, "Session", never)
    monkeypatch.setattr(legacy_guard, "build_opener", never)
    module = import_module(module_name)
    with pytest.raises(LegacyProviderDisabled):
        getattr(module, name)(*args)
    never.assert_not_called()


def test_codal_operator_probe_import_is_inert_and_cli_checks_opt_in(monkeypatch):
    import runpy

    from brsapi import legacy_guard

    monkeypatch.setenv("BRSAPI_ENABLED", "false")
    monkeypatch.setenv("BRSAPI_API_KEY", "fixture-only")
    never = MagicMock(side_effect=AssertionError("network call in offline test"))
    monkeypatch.setattr(legacy_guard.requests, "get", never)
    script = runpy.run_path(str(ROOT / "scripts/test_codal_api.py"), run_name="offline_probe_test")
    assert script["main"]() == 2
    never.assert_not_called()


def test_legacy_codal_does_not_bypass_shared_quota_when_app_is_enabled(monkeypatch):
    monkeypatch.setenv("BRSAPI_ENABLED", "true")
    monkeypatch.setenv("BRSAPI_API_KEY", "fixture-only")
    module = import_module("scripts.archive.codal_fetcher_legacy")
    create = MagicMock(side_effect=AssertionError("network may not start"))
    monkeypatch.setattr(module, "create_session", create)
    with pytest.raises(LegacyProviderDisabled, match="Unmetered BrsApi"):
        module.fetch_announcements("TEST")
    create.assert_not_called()


def test_guarded_urllib_returns_302_without_network_redirect(monkeypatch):
    import io
    from email.message import Message
    from urllib.error import HTTPError
    from urllib.request import HTTPSHandler, Request, build_opener
    from urllib.response import addinfourl

    from brsapi import legacy_guard

    monkeypatch.setenv("BRSAPI_ENABLED", "true")
    monkeypatch.setenv("BRSAPI_API_KEY", "fixture-only")
    calls = []

    class FixtureHTTPS(HTTPSHandler):
        def https_open(self, req):
            calls.append(req.full_url)
            headers = Message()
            headers["Location"] = "https://example.invalid/not-followed"
            response = addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
            response.msg = "Found"
            return response

    monkeypatch.setattr(legacy_guard, "build_opener", lambda redirect: build_opener(redirect, FixtureHTTPS()))
    # Test the legacy opener's defense-in-depth only; live legacy use is denied.
    monkeypatch.setattr(legacy_guard, "require_live_enabled", lambda: None)
    budget = LegacyRequestBudget(1)
    with pytest.raises(HTTPError) as exc:
        legacy_guard.guarded_urlopen(Request("https://example.invalid/provider"), timeout=1, budget=budget)
    assert exc.value.code == 302
    assert calls == ["https://example.invalid/provider"]
    assert budget.used == 1
