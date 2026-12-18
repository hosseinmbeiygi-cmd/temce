"""Passive in-app registry for known public TSETMC routes."""

import ast
import dataclasses
from pathlib import Path
from string import Formatter

import httpx
import pytest
from fastapi import FastAPI

from apps.api.endpoints.data_admin import router
from services.tsetmc_public_registry import PUBLIC_ENDPOINTS, catalog_response


def test_existing_tsetmc_wrappers_are_explicitly_catalogued():
    client_file = Path(__file__).resolve().parents[3] / "services" / "tsetmc_client.py"
    tree = ast.parse(client_file.read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TsetmcClient")
    public_wrappers = {
        node.name.removeprefix("get_")
        for node in cls.body
        if isinstance(node, ast.AsyncFunctionDef) and not node.name.startswith("_")
    }
    assert len(public_wrappers) == 20
    assert {entry.id for entry in PUBLIC_ENDPOINTS} == public_wrappers | {
        "instruments_history_in_day",
        "index_b2_history",
        "legacy_instrument_catalog",
    }


def test_registry_has_only_fixed_public_gets_with_explicit_support():
    assert len(PUBLIC_ENDPOINTS) == 23
    for entry in PUBLIC_ENDPOINTS:
        assert entry.host in {"cdn.tsetmc.com", "service.tsetmc.com"}
        assert entry.method == "GET"
        assert entry.path_template.startswith(("/api/", "/tsev2/"))
        assert "?" not in entry.path_template
        assert entry.parameters == tuple(
            field for _, field, _, _ in Formatter().parse(entry.path_template) if field is not None
        )
        assert not any("token" in key or "key" in key for key, _ in entry.query_parameters)
    with pytest.raises(dataclasses.FrozenInstanceError):
        PUBLIC_ENDPOINTS[0].method = "POST"
    data = catalog_response()
    assert data["exhaustive"] is False
    assert data["endpoint_count"] == len(PUBLIC_ENDPOINTS)
    assert len({(e.host, e.path_template) for e in PUBLIC_ENDPOINTS}) == 23
    statuses = {e.id: (e.evidence, e.archive_support, e.ingestion_support) for e in PUBLIC_ENDPOINTS}
    assert statuses["trade_history"] == ("observed_representative", "known_pipeline", "intraday_write_blocked")
    assert statuses["closing_price_daily_list"][2] == "verified_history_pipeline"
    assert statuses["instrument_list"] == ("existing_reference", "not_verified", "not_verified")
    data["endpoints"].clear()
    assert len(catalog_response()["endpoints"]) == 23


@pytest.mark.asyncio
async def test_actual_data_admin_route_is_passive(monkeypatch):
    import apps.api.endpoints.data_admin as endpoint

    def fail_if_used(*args, **kwargs):
        pytest.fail("catalog must not access DB, provider or worker")

    monkeypatch.setattr(endpoint.direct_tsetmc, "start", fail_if_used)
    monkeypatch.setattr(endpoint.direct_tsetmc, "status", fail_if_used)
    # Production router applies its existing admin dependency to this mount.
    app = FastAPI()
    app.include_router(router, prefix="/data-admin")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/data-admin/tsetmc-public-catalog")
        post = await client.post("/data-admin/tsetmc-public-catalog")
    body = response.json()
    assert response.status_code == 200 and body["success"] is True
    assert body["data"]["endpoint_count"] == 23 and body["data"]["exhaustive"] is False
    assert post.status_code == 405
