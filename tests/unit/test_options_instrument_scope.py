from __future__ import annotations

from models.market_data import StockOptionModel
from models.option import (
    CorporateActionModel,
    OpenInterestHistoryModel,
    OptionContractModel,
    OptionSnapshotModel,
    OptionTradeModel,
    VolatilitySurfaceModel,
)


def test_option_domain_tables_expose_nullable_canonical_instrument_scope() -> None:
    models = (
        OptionContractModel,
        OptionSnapshotModel,
        OptionTradeModel,
        OpenInterestHistoryModel,
        VolatilitySurfaceModel,
        CorporateActionModel,
        StockOptionModel,
    )

    for model in models:
        column = model.__table__.c.instrument_id
        assert column.nullable is True
        assert column.type.length == 50
        assert any(
            index.unique is False and {c.name for c in index.columns} == {"instrument_id"}
            for index in model.__table__.indexes
        )

