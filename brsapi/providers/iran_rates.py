"""No-key Iranian gold and currency rate provider.

NerkhAra publishes Tehran free-market rates as JSON.  This adapter deliberately
keeps the provider's unit and freshness metadata intact; it does not convert
Toman/Rial or turn a stale quote into a live one.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx

from core.fix_network import fix_network

fix_network()


NERKHARA_LATEST_URL = "https://nerkhara.com/api/v1/latest.json"
IRAN_MARKET_POPULAR_URL = (
    "https://raw.githubusercontent.com/iran-market/iran-market.github.io/main/data/popular.json"
)


class NerkhAraProvider:
    """Fetch and normalize NerkhAra's latest Iranian market rates."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._transport = transport
        self._timeout = timeout

    async def fetch_rows(self) -> list[dict[str, Any]]:
        """Return rows compatible with ``GoldCurrencyProPriceModel``."""
        client_kwargs: dict[str, Any] = {"timeout": self._timeout, "trust_env": False}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.get(NERKHARA_LATEST_URL)
            response.raise_for_status()
            payload = response.json()

        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise ValueError("NerkhAra payload must contain a list in 'items'")

        fetched_at = datetime.now(UTC).isoformat(timespec="milliseconds")
        rows: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            symbol = item.get("id")
            price = item.get("price")
            if not isinstance(symbol, str) or not symbol.strip():
                continue
            if not isinstance(price, (int, float)) or isinstance(price, bool):
                continue

            updated = item.get("updated_utc")
            updated_dt = _parse_datetime(updated)
            rows.append(
                {
                    "section": _section_for(item),
                    "symbol": symbol,
                    "name_en": _name(item, "en"),
                    "name": _name(item, "fa"),
                    "sign": None,
                    "price": float(price),
                    "change_value": None,
                    "change_percent": _number_or_none(item.get("change_pct")),
                    "unit": item.get("unit") or "IRT",
                    "url_base_icon": None,
                    "path_icon": None,
                    "date": updated_dt.date().isoformat() if updated_dt else None,
                    "time": updated_dt.time().isoformat(timespec="seconds") if updated_dt else None,
                    "time_unix": int(updated_dt.timestamp()) if updated_dt else None,
                    "fetched_at": fetched_at,
                    "raw_json": json.dumps(
                        {"provider": "nerkhara", "payload": payload, "item": item},
                        ensure_ascii=False,
                    ),
                }
            )
        return rows


class IranMarketProvider:
    """Read the public 30-minute Iranian market snapshot archive."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._transport = transport
        self._timeout = timeout

    async def fetch_rows(self) -> list[dict[str, Any]]:
        client_kwargs: dict[str, Any] = {"timeout": self._timeout, "trust_env": False}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.get(IRAN_MARKET_POPULAR_URL)
            response.raise_for_status()
            payload = response.json()

        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            raise ValueError("Iran Market payload must contain a list in 'data'")

        fetched_at = datetime.now(UTC).isoformat(timespec="milliseconds")
        rows: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            price = item.get("price")
            if not isinstance(symbol, str) or not symbol.strip():
                continue
            if not isinstance(price, (int, float)) or isinstance(price, bool):
                continue
            updated = item.get("timestamp_tehran")
            updated_dt = _parse_datetime(updated)
            rows.append(
                {
                    "section": _section_for_symbol(symbol),
                    "symbol": symbol,
                    "name_en": None,
                    "name": item.get("name"),
                    "sign": None,
                    "price": float(price),
                    "change_value": None,
                    "change_percent": _number_or_none(item.get("change_percent")),
                    "unit": item.get("currency") or "IRT",
                    "url_base_icon": None,
                    "path_icon": None,
                    "date": updated_dt.date().isoformat() if updated_dt else None,
                    "time": updated_dt.time().isoformat(timespec="seconds") if updated_dt else None,
                    "time_unix": int(updated_dt.timestamp()) if updated_dt else None,
                    "fetched_at": fetched_at,
                    "raw_json": json.dumps(
                        {"provider": "iran_market", "payload": payload, "item": item},
                        ensure_ascii=False,
                    ),
                }
            )
        return rows


class IranRatesProvider:
    """Use NerkhAra first and the public archive only on failure/empty data."""

    def __init__(
        self,
        *,
        primary: NerkhAraProvider | None = None,
        fallback: IranMarketProvider | None = None,
    ) -> None:
        self._primary = primary or NerkhAraProvider()
        self._fallback = fallback or IranMarketProvider()

    async def fetch_rows(self) -> list[dict[str, Any]]:
        try:
            rows = await self._primary.fetch_rows()
            if rows:
                return rows
        except Exception:
            pass
        return await self._fallback.fetch_rows()


def _section_for(item: dict[str, Any]) -> str:
    family = str(item.get("family") or "").lower()
    symbol = str(item.get("id") or "").lower()
    if family in {"gold", "coin", "precious_metal"} or symbol.startswith(("gold-", "coin-", "xau", "xag")):
        return "gold"
    if family in {"crypto", "cryptocurrency"}:
        return "cryptocurrency"
    return "currency"


def _section_for_symbol(symbol: str) -> str:
    normalized = symbol.upper()
    if normalized.startswith(("GOLD_", "COIN_", "XAU", "XAG")):
        return "gold"
    if normalized.startswith(("BTC_", "ETH_", "SOL_")):
        return "cryptocurrency"
    return "currency"


def _name(item: dict[str, Any], language: str) -> str | None:
    names = item.get("name")
    if isinstance(names, dict):
        value = names.get(language)
        return str(value) if value is not None else None
    return None


def _number_or_none(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
