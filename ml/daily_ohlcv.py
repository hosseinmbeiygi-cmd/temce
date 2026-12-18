"""Shared post-close sample contract for daily quote training and scoring."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from ml.features.price_features import PriceFeatures
from ml.features.technical_features import TechnicalFeatures

HOLDOUT_CONTRACT = "daily_quotes_purged_return_v1"
MIN_TRAIN_SAMPLES = 120
MIN_HOLDOUT_SAMPLES = 40
HORIZON = 1
_BAR_FIELDS = ("open", "high", "low", "close", "volume")
_NON_FEATURE_FIELDS = {"date", "time", "symbol"}


def latest_completed_day() -> date:
    # Live daily quote rows are not proof of finalization. Use dates strictly
    # before the current Tehran calendar day until the source verifies close.
    tehran_now = datetime.now(timezone(timedelta(hours=3, minutes=30)))
    return tehran_now.date() - timedelta(days=1)


def quotes_to_daily_frame(quotes) -> pd.DataFrame:
    """Reject ambiguous IDs/duplicate sessions; do not guess a close."""
    daily = [q for q in quotes if str(q.timeframe).lower().strip() == "1d"]
    if not daily:
        raise ValueError("no daily quotes")
    instrument_ids = {str(q.instrument_id or "").strip() for q in daily}
    if len(instrument_ids) != 1 or "" in instrument_ids:
        raise ValueError("daily quotes lack one unambiguous instrument identity")
    frame = pd.DataFrame([
        {
            "date": q.gregorian_date or q.date,
            "open": q.price_open or q.price_first,
            "high": q.price_high or q.price_max,
            "low": q.price_low or q.price_min,
            "close": q.price_close,
            "volume": q.volume,
        }
        for q in daily
    ])
    frame.attrs["instrument_id"] = next(iter(instrument_ids))
    return checked_daily_frame(frame)


def checked_daily_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty or not {"date", *_BAR_FIELDS}.issubset(df.columns):
        raise ValueError("daily OHLCV rows missing")

    def canonical_day(value):
        if pd.isna(value):
            raise ValueError("invalid Gregorian market date")
        if isinstance(value, date):
            parsed = value.date() if hasattr(value, "date") else value
        elif isinstance(value, str):
            parsed = date.fromisoformat(value)
            if value != parsed.isoformat():
                raise ValueError("invalid Gregorian market date")
        else:
            raise ValueError("invalid Gregorian market date")
        if not 1900 <= parsed.year <= 2200:
            raise ValueError("date is not on the expected Gregorian timeline")
        return pd.Timestamp(parsed)

    frame = df.loc[:, ["date", *_BAR_FIELDS]].reset_index(drop=True)
    frame["date"] = frame["date"].map(canonical_day)
    frame = frame.sort_values("date", kind="stable").set_index("date", drop=False)
    if not frame.index.is_unique:
        raise ValueError("duplicate daily quote dates")

    for column in _BAR_FIELDS:
        frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
    if not np.isfinite(frame[list(_BAR_FIELDS)].to_numpy()).all():
        raise ValueError("incomplete or non-finite daily OHLCV")
    if (
        (frame[list(_BAR_FIELDS[:-1])] <= 0).any().any()
        or (frame["volume"] < 0).any()
        or (frame["low"] > frame[["open", "close"]].min(axis=1)).any()
        or (frame["high"] < frame[["open", "close"]].max(axis=1)).any()
    ):
        raise ValueError("invalid daily OHLCV bounds")
    return frame


def feature_frame(
    bars: pd.DataFrame,
    price_features: PriceFeatures,
    technical_features: TechnicalFeatures,
) -> pd.DataFrame:
    """Compute point-in-time features at the session's completed close."""
    combined = price_features.compute(bars).to_df().copy()
    technical = technical_features.compute(bars.rename(columns={
        "open": "price_open", "high": "price_high", "low": "price_low", "close": "price_close",
    })).to_df()
    for col in technical.columns:
        if col not in combined.columns:
            combined[col] = technical[col]
    names = [name for name in combined.columns if name not in _NON_FEATURE_FIELDS]
    return combined[names].replace([np.inf, -np.inf], np.nan).dropna()


def verified_holdout(params: dict, symbol: str, *, instrument_id: str | None = None) -> dict:
    """Reject old artifacts or ones not tied to this symbol/identity."""
    ev = params.get("holdout") if isinstance(params, dict) else None
    if not isinstance(ev, dict) or ev.get("contract") != HOLDOUT_CONTRACT:
        raise ValueError("model has no audited chronological holdout evidence")
    if not symbol.strip() or symbol != ev.get("symbol"):
        raise ValueError("model was not validated for this symbol")
    verified_id = ev.get("instrument_id")
    if not isinstance(verified_id, str) or not verified_id.strip():
        raise ValueError("model holdout has no stable instrument identity")
    if instrument_id is not None and instrument_id != verified_id:
        raise ValueError("model instrument identity disagrees with quotes")
    try:
        # Metadata is emitted by the audited trainer, never inferred from model size.
        train_last = date.fromisoformat(ev["last_training_target_date"])
        val_start = date.fromisoformat(ev["first_holdout_feature_date"])
        val_end = date.fromisoformat(ev["last_holdout_target_date"])
        proven = (
            ev["train_samples"] >= MIN_TRAIN_SAMPLES
            and ev["holdout_samples"] >= MIN_HOLDOUT_SAMPLES
            and ev["purged_samples"] >= HORIZON
            and train_last < val_start < val_end
            and ev["baseline"]["demonstrated_skill"] is True
            and ev["baseline"]["relative_mae_improvement"] >= 0.02
            and ev["baseline"]["relative_mae_improvement"] <= 1
            and ev["baseline"]["beats_stronger_naive_in_both_halves"] is True
        )
    except (ValueError, KeyError, TypeError):
        proven = False
    if not proven:
        raise ValueError("model did not demonstrate validated holdout skill")
    return ev
