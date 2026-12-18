"""Codal canonical-data writes must be restricted to administrators."""

from __future__ import annotations

from fastapi.routing import APIRoute

from apps.api.endpoints.codal import router


def _create_route() -> APIRoute:
    for route in router.routes:
        if isinstance(route, APIRoute) and route.path == "/{instrument_id}" and "POST" in route.methods:
            return route
    raise AssertionError("Codal create route not found")


def test_codal_canonical_write_requires_admin_role() -> None:
    route = _create_route()
    guards = [dep.call for dep in route.dependant.dependencies]

    assert any(
        getattr(guard, "__auth_guard__", False)
        and any(
            isinstance(getattr(cell, "cell_contents", None), tuple)
            and "admin" in getattr(cell, "cell_contents", ())
            for cell in (getattr(guard, "__closure__", None) or ())
        )
        for guard in guards
    ), "canonical Codal writes must use require_roles('admin')"
