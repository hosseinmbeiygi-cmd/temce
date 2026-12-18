from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from schemas.api.legal import LegalDisclaimerMixin


class MlPredictionRequest(BaseModel):
    symbol: str
    model_name: str = "default"
    features: dict[str, Any] = Field(default_factory=dict)
    horizon: int = 5


class MlPredictionResponse(BaseModel, LegalDisclaimerMixin):
    symbol: str = ""
    model_name: str = ""
    predictions: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float | None = None
    feature_importance: dict[str, float] = Field(default_factory=dict)
    generated_at: str = ""


class MlTrainRequest(BaseModel):
    experiment_name: str = "default"
    model_type: str = "xgboost"
    symbols: list[str] = Field(default_factory=list)
    target: str = "price_change_pct"
    features: list[str] = Field(default_factory=list)
    start_date: str = ""
    end_date: str = ""
    params: dict[str, Any] = Field(default_factory=dict)
    test_size: float = 0.2


class MlTrainResponse(BaseModel):
    run_id: str
    experiment_name: str = ""
    model_type: str = ""
    status: str = "started"
    message: str = ""


class MlLifecycleTransitionRequest(BaseModel):
    target_stage: str = Field(min_length=1, max_length=20)
    approval_actor_id: str | None = Field(default=None, min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=2000)
    metrics: dict[str, Any] | None = None


class MlLifecycleRollbackRequest(BaseModel):
    target_stage: Literal["archived", "deprecated"] = "archived"
    approval_actor_id: str = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=2000)
    metrics: dict[str, Any] | None = None
