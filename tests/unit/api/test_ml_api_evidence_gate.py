from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.api.endpoints.ml import _map_real_prediction, predict
from core.result import Result


@pytest.mark.asyncio
async def test_symbol_failure_never_falls_back_to_features():
    service=SimpleNamespace(predict_real=AsyncMock(return_value=Result.fail("No validated artifact")),
                            predict=AsyncMock())
    r=await predict("test-model",{"symbol":"TEST","price_close":100},service=service)
    assert r.success is False
    assert "validated" in r.error["message"]
    service.predict.assert_not_awaited()


def test_batch_does_not_conflate_forecast_and_evaluation():
    r=_map_real_prediction("TEST","xgb",{"prediction":102,"last_price":100,
                    "evaluation":{"mae":0.04},"confidence":None},"batch",0.1,True)
    assert r["prediction"]==102 and r["evaluation"]=={"mae":0.04}
    assert [r[k] for k in ("confidence","accuracy","f1_score","mse")]==[None]*4
    failed=_map_real_prediction("TEST","xgb",None,"batch",0.1,False)
    assert failed["prediction"] is None and failed["prediction_failed"] is True
