"""The public fund shape must expose the real dual-date when legacy text is empty."""

from __future__ import annotations

from datetime import date

from apps.api.endpoints.funds import _fund_model_to_dict
from models.fund import FundModel


def test_fund_serializer_falls_back_to_gregorian_date() -> None:
    row = FundModel(
        id="fund-3",
        symbol="نماد۳",
        name="صندوق ۳",
        snapshot_date=None,
        gregorian_date=date(2026, 12, 3),
    )

    assert _fund_model_to_dict(row)["snapshot_date"] == "2026-12-03"
