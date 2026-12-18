"""Pydantic schema describing a serialized market-ML pipeline.

Why a manifest?
---------------
A sklearn ``Pipeline`` saved with :mod:`joblib` only round-trips the *fitted*
state \u2014 it does not remember:

* which features were declared as required,
* what value-range the features historically occupied,
* which lookback the longest indicator used,
* which git commit / library versions produced the artifact.

When we evaluate a model on freshly ingested data we need all of these so
that:

1. we reject inputs that are missing declared features (fail-fast);
2. we reject inputs whose feature ranges are wildly out of distribution;
3. we can reproduce a model from a saved artifact even weeks later.

This module defines two pydantic ``BaseModel``\u00ads:

* :class:`FeatureSchema` \u2014 one feature's name, dtype, optional bounds.
* :class:`PipelineManifest` \u2014 the full description of a serialized
  pipeline (feature list + transformer params + model params).

A small helper, :func:`validate_features_against_schema`, performs the
``fit``-time guard.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator

# ---------------------------------------------------------------------------
# FeatureSchema
# ---------------------------------------------------------------------------


class FeatureSchema(BaseModel):
    """Description of one feature column the pipeline expects."""

    model_config = ConfigDict(frozen=False, extra="forbid")

    name: str = Field(..., min_length=1, description="Output column name produced by transformer")
    dtype: Literal["float32", "float64", "int64"] = "float64"
    lookback: int = Field(0, ge=0, description="Minimum lookback bars of history required")
    lower_bound: float | None = Field(None, description="Soft lower bound (fails outside)")
    upper_bound: float | None = Field(None, description="Soft upper bound (fails outside)")
    nullable: bool = Field(False, description="If False, presence of NaN in this column fails")

    @field_validator("name")
    @classmethod
    def _name_must_be_str(cls, v: object) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("name must be a non-empty string")
        return v


# ---------------------------------------------------------------------------
# PipelineManifest
# ---------------------------------------------------------------------------


class PipelineManifest(BaseModel):
    """Description of a serialized pipeline."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    transform_version: str = "0.1.0"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    feature_schema: list[FeatureSchema] = Field(default_factory=list)
    feature_names: list[str] = Field(default_factory=list)

    transformer_steps: list[dict[str, Any]] = Field(default_factory=list)
    model_class: str = Field("", description="sklearn class path of the final estimator")
    model_params: dict[str, Any] = Field(default_factory=dict)

    train_window: dict[str, Any] = Field(
        default_factory=dict,
        description="e.g. {'start': '2020-01-01', 'end': '2024-01-01', 'rows': 1000}",
    )

    metrics: dict[str, float] = Field(
        default_factory=dict,
        description="Recorded metric values (e.g. val_rmse, val_r2, val_ic)",
    )

    @field_validator("feature_names")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(v) != len(set(v)):
            raise ValueError("feature_names must be unique")
        return v

    # -- Helpers ------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PipelineManifest:
        return cls.model_validate(data)


# ---------------------------------------------------------------------------
# Validation helper
# ---------------------------------------------------------------------------


class SchemaValidationError(ValueError):
    """Raised when input features do not satisfy a PipelineManifest."""


_EXPECTED_NUMERIC_DTYPES = {
    "float32": ["float32"],
    "float64": ["float64", "float32"],
    "int64": ["int64", "int32", "int16", "int8", "uint8", "uint16", "uint32", "uint64"],
}


def validate_features_against_schema(features: pd.DataFrame, manifest: PipelineManifest) -> None:
    """Raise ``SchemaValidationError`` if ``features`` does not match ``manifest``.

    Checks performed:

    1. every required feature name is present;
    2. dtype compatibility (float columns vs ``float32/64`` declared);
    3. NaN presence (when ``nullable=False``);
    4. soft bounds (when ``lower_bound`` / ``upper_bound`` are set).
    """
    if not isinstance(features, pd.DataFrame):
        raise SchemaValidationError(
            f"validate_features_against_schema expects a DataFrame, got {type(features).__name__}"
        )

    declared = set(manifest.feature_names)
    provided = set(features.columns)
    missing = declared - provided
    if missing:
        raise SchemaValidationError(
            f"Missing required features: {sorted(missing)}. "
            f"The pipeline expects {sorted(declared)} but received {sorted(provided)}."
        )

    # Build a name -> spec lookup
    by_name = {spec.name: spec for spec in manifest.feature_schema}

    for col in manifest.feature_names:
        spec = by_name.get(col)
        if spec is None:
            continue

        series = features[col]
        # dtype
        actual_kind = series.dtype.kind
        if spec.dtype.startswith("float") and actual_kind not in ("f",):
            raise SchemaValidationError(
                f"Feature '{col}' expected dtype {spec.dtype}, got {series.dtype}"
            )
        if spec.dtype == "int64" and actual_kind not in ("i", "u"):
            raise SchemaValidationError(
                f"Feature '{col}' expected dtype int64, got {series.dtype}"
            )

        # NaN
        if not spec.nullable and series.isna().any():
            n = int(series.isna().sum())
            raise SchemaValidationError(
                f"Feature '{col}' has {n} NaN values but nullable=False"
            )

        # soft bounds
        if spec.lower_bound is not None or spec.upper_bound is not None:
            numeric = pd.to_numeric(series, errors="coerce").dropna()
            if not numeric.empty:
                if spec.lower_bound is not None and (numeric < spec.lower_bound).any():
                    bad = float(numeric.min())
                    raise SchemaValidationError(
                        f"Feature '{col}' has value {bad} below lower_bound={spec.lower_bound}"
                    )
                if spec.upper_bound is not None and (numeric > spec.upper_bound).any():
                    bad = float(numeric.max())
                    raise SchemaValidationError(
                        f"Feature '{col}' has value {bad} above upper_bound={spec.upper_bound}"
                    )


def build_schema_from_dataframe(df: pd.DataFrame, lookbacks: dict[str, int] | None = None,
                                bounds: dict[str, tuple[float | None, float | None]] | None = None,
                                nullable: dict[str, bool] | None = None) -> list[FeatureSchema]:
    """Generate a :class:`FeatureSchema` list from a fitted-output DataFrame.

    Useful when capturing the *fitted* output of the transformers so the
    schema is exactly the columns the model actually saw.
    """
    if not isinstance(df, pd.DataFrame):
        raise TypeError(f"expected DataFrame, got {type(df).__name__}")
    specs: list[FeatureSchema] = []
    lookbacks = lookbacks or {}
    bounds = bounds or {}
    nullable = nullable or {}
    for col in df.columns:
        kind = df[col].dtype.kind
        if kind == "f":
            dtype: Literal["float32", "float64", "int64"] = "float64"
        elif kind in ("i", "u"):
            dtype = "int64"
        else:
            # fall back to float64 \u2014 pipeline transformers emit floats
            dtype = "float64"
        lo, hi = bounds.get(col, (None, None))
        specs.append(
            FeatureSchema(
                name=col,
                dtype=dtype,
                lookback=int(lookbacks.get(col, 0)),
                lower_bound=lo,
                upper_bound=hi,
                nullable=bool(nullable.get(col, False)),
            )
        )
    return specs


def numeric_array(features: pd.DataFrame, columns: list[str]) -> np.ndarray:
    """Return a contiguous float64 ndarray for the requested columns."""
    if not columns:
        return np.empty((len(features), 0), dtype=np.float64)
    return np.ascontiguousarray(features[columns].astype(np.float64).to_numpy())
