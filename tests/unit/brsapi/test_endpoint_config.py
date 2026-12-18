from __future__ import annotations

from brsapi.config import BrsApiEndpoints


def test_index_endpoint_defaults_to_provider_valid_main_market_type() -> None:
    assert BrsApiEndpoints.INDEX.default_params["type"] == "1"
    assert "type" in BrsApiEndpoints.INDEX.required_params

