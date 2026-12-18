"""Regression tests for fund snapshot-date provenance."""

from __future__ import annotations

from datetime import date

from models.fund import FundModel
from repositories.fund_repository import _FundDbRepo


def test_domain_mapping_uses_authoritative_gregorian_date_for_legacy_row() -> None:
    row = FundModel(
        id="fund-1",
        symbol="نماد",
        name="صندوق",
        gregorian_date=date(2026, 12, 3),
        snapshot_date=None,
    )

    mapped = _FundDbRepo(session=None)._to_domain(row)

    assert mapped.extra["snapshot_date"] == "2026-12-03"


def test_domain_mapping_prefers_source_snapshot_date_when_present() -> None:
    row = FundModel(
        id="fund-2",
        symbol="نماد۲",
        name="صندوق ۲",
        gregorian_date=date(2026, 12, 2),
        snapshot_date="2026-12-03",
    )

    mapped = _FundDbRepo(session=None)._to_domain(row)

    assert mapped.extra["snapshot_date"] == "2026-12-03"
