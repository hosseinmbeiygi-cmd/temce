"""Load audited, local BrsApi historical candles for stress scenarios.

Stress tests must not silently turn into synthetic-data tests when the cleaned
dataset is unavailable.  This small adapter keeps the fixture contract in one
place and fails closed when the required historical source is missing.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CLEANED_ROOT = _REPO_ROOT / "data" / "brsapi_cleaned" / "tsetmc-fund-candlestick"


@dataclass(frozen=True, slots=True)
class HistoricalTemplate:
    source_path: Path
    symbol: str
    bars: tuple[dict[str, Any], ...]


def _normalize_bar(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    date = str(row.get("date") or "").strip()
    if not date:
        return None
    try:
        values = {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in values.values()):
        return None
    if min(values["open"], values["high"], values["low"], values["close"]) <= 0:
        return None
    if values["volume"] < 0:
        return None
    if values["high"] < max(values["open"], values["close"], values["low"]):
        return None
    if values["low"] > min(values["open"], values["close"], values["high"]):
        return None
    return {"date": date, **values}


def _repo_relative(path: Path) -> Path:
    try:
        return path.resolve().relative_to(_REPO_ROOT)
    except ValueError:
        return path.resolve()


@lru_cache(maxsize=16)
def _load_cached(root_string: str, limit: int | None, minimum_bars: int) -> tuple[HistoricalTemplate, ...]:
    root = Path(root_string)
    files = sorted(root.glob("*.json"))
    if not files:
        raise FileNotFoundError(f"cleaned BrsApi daily candles not found under {root}")

    templates: list[HistoricalTemplate] = []
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        rows = payload.get("candle_daily_adjusted") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            continue
        bars = tuple(sorted((bar for row in rows if (bar := _normalize_bar(row))), key=lambda item: item["date"]))
        if len(bars) < minimum_bars:
            continue
        symbol = str(payload.get("l18") or path.stem).strip()
        templates.append(HistoricalTemplate(_repo_relative(path), symbol, bars))
        if limit is not None and len(templates) >= limit:
            break

    if not templates:
        raise ValueError(
            f"cleaned BrsApi daily candles contain no usable templates with at least {minimum_bars} bars"
        )
    if limit is not None and len(templates) < limit:
        raise ValueError(
            f"cleaned BrsApi daily candles contain only {len(templates)} usable templates; "
            f"need {limit} with at least {minimum_bars} bars"
        )
    return tuple(templates)


def load_cleaned_daily_templates(
    *,
    root: Path | None = None,
    limit: int | None = 8,
    minimum_bars: int = 30,
) -> tuple[HistoricalTemplate, ...]:
    """Return verified cleaned daily templates, or fail closed."""

    if (limit is not None and limit < 1) or minimum_bars < 1:
        raise ValueError("limit and minimum_bars must be positive")
    return _load_cached(str((root or DEFAULT_CLEANED_ROOT).resolve()), limit, minimum_bars)
