from __future__ import annotations

from models.market_data import (
    CommodityCertificateModel,
    CommodityFundModel,
    CommodityFuturesModel,
    CommodityGlobalPriceModel,
    CommodityOptionModel,
    CommodityTradeModel,
    GoldCurrencyPriceModel,
)
from src.gold_desk.models import GoldFundNAVModel, GoldSnapshotModel


def test_gold_and_commodity_data_tables_expose_nullable_canonical_scope() -> None:
    models = (
        GoldCurrencyPriceModel,
        CommodityTradeModel,
        CommodityFuturesModel,
        CommodityCertificateModel,
        CommodityGlobalPriceModel,
        CommodityFundModel,
        CommodityOptionModel,
        GoldSnapshotModel,
        GoldFundNAVModel,
    )

    for model in models:
        column = model.__table__.c.instrument_id
        assert column.nullable is True
        assert column.type.length == 50
        assert any(
            index.unique is False and {c.name for c in index.columns} == {"instrument_id"}
            for index in model.__table__.indexes
        )

