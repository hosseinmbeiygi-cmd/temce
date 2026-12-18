from __future__ import annotations

from models.instrument_master import InstrumentMasterModel


def test_instrument_master_does_not_assume_l18_market_is_unique() -> None:
    constraints = {constraint.name for constraint in InstrumentMasterModel.__table__.constraints}
    indexes = {
        tuple(column.name for column in index.columns)
        for index in InstrumentMasterModel.__table__.indexes
    }

    assert "uq_instrument_master_l18_market" not in constraints
    assert ("l18", "market") in indexes
