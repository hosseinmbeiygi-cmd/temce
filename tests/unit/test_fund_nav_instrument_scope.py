from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from models.fund_enterprise import FundNavHistoryModel


def test_fund_nav_history_has_optional_canonical_instrument_scope() -> None:
    column = FundNavHistoryModel.__table__.c.instrument_id

    assert column.nullable is True
    assert any(fk.target_fullname == "instrument_master.id" for fk in column.foreign_keys)


class _Session:
    def __init__(self) -> None:
        self.params = None

    async def execute(self, _statement, params):
        self.params = params

    async def commit(self) -> None:
        return None


class _LookupSession:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, _statement, _params):
        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def fetchall(self):
                return self._rows

        return _Result(self.rows)


@pytest.mark.asyncio
async def test_nav_identity_resolver_accepts_only_one_exact_match() -> None:
    from services.fund_read_through import FundReadThroughService

    service = FundReadThroughService(
        _LookupSession([("inst-fmelli",)]),
        adapter=SimpleNamespace(db_session=None),
    )

    assert await service._exact_instrument_id_for_fund("tse:فملی") == "inst-fmelli"


@pytest.mark.asyncio
async def test_nav_identity_resolver_rejects_ambiguous_matches() -> None:
    from services.fund_read_through import FundReadThroughService

    service = FundReadThroughService(
        _LookupSession([("inst-1",), ("inst-2",)]),
        adapter=SimpleNamespace(db_session=None),
    )

    assert await service._exact_instrument_id_for_fund("tse:فملی") is None


@pytest.mark.asyncio
async def test_nav_read_through_writes_only_explicit_provider_identity() -> None:
    from services.fund_read_through import FundReadThroughService

    session = _Session()
    service = FundReadThroughService(session, adapter=SimpleNamespace(db_session=None))

    await service._upsert_nav(
        "tse:فملی",
        {
            "nav_date": date(2026, 12, 6),
            "ins_id": "inst-fmelli",
            "nav_issue": 101.0,
            "nav_redemption": 100.0,
        },
    )

    assert session.params["iid"] == "inst-fmelli"
