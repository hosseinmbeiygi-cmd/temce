"""Private-first safety defaults for the live BrsApi connector."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from brsapi.config import BrsApiSettings


def test_live_brsapi_is_disabled_until_explicitly_enabled(monkeypatch) -> None:
    monkeypatch.delenv("BRSAPI_ENABLED", raising=False)
    settings = BrsApiSettings(_env_file=None)

    assert settings.enabled is False
    assert settings.global_daily_limit == 5000
    assert settings.global_5min_limit == 1000


def test_default_sync_window_matches_tehran_exchange() -> None:
    settings = BrsApiSettings(_env_file=None)

    assert settings.market_open == "08:45"
    assert settings.market_close == "12:30"


@pytest.mark.parametrize(
    ("field", "value"),
    [("global_daily_limit", 5001), ("global_5min_limit", 1001)],
)
def test_free_tier_limits_cannot_be_raised_without_a_code_change(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        BrsApiSettings(_env_file=None, **{field: value})
