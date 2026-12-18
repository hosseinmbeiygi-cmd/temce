"""Unit coverage for tenant scoping of news-tag admin audit writes."""

from __future__ import annotations

import pytest


class _CaptureSession:
    def __init__(self) -> None:
        self.statement = None
        self.params = None

    async def execute(self, statement, params):
        self.statement = statement
        self.params = params


@pytest.mark.asyncio
async def test_news_tag_audit_write_includes_trusted_tenant_id():
    from apps.api.endpoints.news_tag_map_admin import _audit

    session = _CaptureSession()
    await _audit(
        session,
        action="news_tag_map.manual_set",
        entity_id="tag-1",
        actor="admin-1",
        tenant_id="tenant-1",
    )

    assert "tenant_id" in str(session.statement)
    assert session.params["tenant_id"] == "tenant-1"
