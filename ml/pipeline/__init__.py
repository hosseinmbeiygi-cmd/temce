"""Reproducible feature-store + training/inference pipeline for Iranian markets.

Public API
----------
- :class:`MarketMLPipeline`        — single facade wrapping a sklearn Pipeline
- :class:`PipelineManifest`        — versioned schema describing a serialized pipeline
- :class:`FeatureSchema`           — single-feature spec (name, dtype, lookback bounds)
- :class:`TemporalTrainValTestSplit`— anti-leak temporal split (purge + embargo)
- :func:`walk_forward_cv`          — k-fold walk-forward generator with purge/embargo
- :func:`serialize` / :func:`deserialize` — save/load with schema validation
- Transformer classes:
  :class:`LogReturns`,
  :class:`RollingVolatility`,
  :class:`RelativeStrengthIndex`,
  :class:`OrderBookImbalance`,
  :class:`BuyerSellerPowerIndex`,
  :class:`LiquidityShock`,
  :class:`MarketImputer`,
  :class:`FeatureUnionFrame` (composes transformers into a single frame)

The package is independent of :mod:`ml.features` and :mod:`ml.models` \u2014 it
implements its own sklearn-compatible primitives so the contract tests
do not depend on the rest of the codebase. It does, however, follow the
project's anti-intrabar-leak convention: every indicator is shifted by
one bar before being returned so feature row ``t`` depends only on data
strictly before bar ``t``.
"""

from __future__ import annotations

from ml.pipeline.features import (
    BuyerSellerPowerIndex,
    FrameTransformer,
    LiquidityShock,
    LogReturns,
    OrderBookImbalance,
    RelativeStrengthIndex,
    RollingVolatility,
)
from ml.pipeline.imputer import MarketImputer
from ml.pipeline.schema import FeatureSchema, PipelineManifest, validate_features_against_schema
from ml.pipeline.temporal_split import (
    TemporalTrainValTestSplit,
    WalkForwardFold,
    walk_forward_cv,
)

__all__ = [
    # transformers
    "FrameTransformer",
    "LogReturns",
    "RollingVolatility",
    "RelativeStrengthIndex",
    "OrderBookImbalance",
    "BuyerSellerPowerIndex",
    "LiquidityShock",
    "MarketImputer",
    # pipeline
    "MarketMLPipeline",
    "build_default_pipeline",
    # schema
    "FeatureSchema",
    "PipelineManifest",
    "validate_features_against_schema",
    # temporal split
    "TemporalTrainValTestSplit",
    "WalkForwardFold",
    "walk_forward_cv",
    # io
    "serialize",
    "deserialize",
]

_OPTIONAL_EXPORTS = {
    "MarketMLPipeline": "ml.pipeline.pipeline",
    "build_default_pipeline": "ml.pipeline.pipeline",
    "deserialize": "ml.pipeline.serialization",
    "serialize": "ml.pipeline.serialization",
}


def __getattr__(name: str):
    """Do not break available temporal validation with missing research modules."""
    from importlib import import_module

    module = _OPTIONAL_EXPORTS.get(name)
    if not module:
        raise AttributeError(name)
    try:
        return getattr(import_module(module), name)
    except ModuleNotFoundError as exc:
        if exc.name != module:
            raise
        raise AttributeError(f"Optional ML pipeline component is not installed: {name}") from exc
