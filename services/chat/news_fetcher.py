"""NewsFetcher — Fetch news from multiple Persian financial sources (Level 16).

Supports:
- RSS feeds from major Persian financial news sites
- BrsApi news endpoints
- Codal announcements

BrsApi traffic is routed through the shared ``BrsApiClient`` so the persistent
daily budget, 5-minute window, and post-302 circuit are applied to this path as
well. RSS fetching remains a separate best-effort source.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

from brsapi.client import BrsApiClient
from brsapi.config import EndpointCategory, EndpointConfig
from core.logging import get_logger
from core.time import utc_now_naive

logger = get_logger(__name__)

# WS4: wall-clock guard on RSS + BrsApi fetch (7 sources × up to 10s each = 70s worst case).
# Patched to a small value in tests to exercise the timeout path without real HTTP.
NEWS_FETCH_TIMEOUT_SECONDS: float = 30.0

# Try to import feedparser once
try:
    import feedparser as _feedparser
    HAS_FEEDPARSER = True
except ImportError:
    _feedparser = None
    HAS_FEEDPARSER = False
    logger.warning("feedparser not installed — RSS news fetching disabled")


# ``/Market/News.php`` is not part of the verified endpoint inventory supplied
# by the provider. Keep its internal bucket deliberately conservative until the
# provider publishes a contract; using the central client is still mandatory
# so an unverified endpoint cannot bypass the shared budget/circuit breaker.
BRSAPI_NEWS_ENDPOINT = EndpointConfig(
    path="/Market/News.php",
    category=EndpointCategory.COMMODITY,
    rate_limit_per_minute=1,
    sync_interval_seconds=300,
    required_params=("key", "l18"),
    optional_params=("days",),
    ttl_cache_seconds=300,
)


class NewsFetcher:
    """Fetch financial news from multiple Persian sources."""

    RSS_SOURCES: dict[str, str] = {
        "بورس پرس": "https://boursepress.ir/feed",
        "اقتصاد نیوز": "https://www.eghtesadnews.com/feed",
        "فردای اقتصاد": "https://www.fardayeeghtesad.com/rss",
        "ایسنا (اقتصادی)": "https://www.isna.ir/rss/tp/68",
        "اقتصاد آنلاین": "https://www.eghtesadonline.com/feeds",
        "اکوایران": "https://ecoiran.com/feeds",
        "تجارت نیوز": "https://tejaratnews.com/feed",
    }

    API_ENDPOINTS: dict[str, str] = {
        "brsapi": "https://Api.BrsApi.ir/Market/News.php",
        "tsetmc": "https://api.tsetmc.com/api/News/GetBySymbol",
    }

    def __init__(self, brsapi_key: str | None = None):
        self._brsapi_key = brsapi_key
        self._timeout = 10.0
        self._cache: dict[str, tuple[Any, float]] = {}
        self._cache_ttl = 300  # 5 minutes
        # Bounded: a runaway symbol/day_back combination space must not grow
        # the dict without limit (memory-safety audit).
        self._cache_max = 512

    async def fetch_news_for_symbol(self, symbol: str, days_back: int = 3) -> list[dict[str, Any]]:
        """Fetch news related to a specific symbol (async)."""
        import time
        cache_key = f"news:{symbol}:{days_back}"
        cached = self._cache.get(cache_key)
        if cached and time.time() - cached[1] < self._cache_ttl:
            return cached[0]

        # Run blocking I/O in thread pool; guard against stalled RSS sources (WS4).
        try:
            all_news = await asyncio.wait_for(
                asyncio.to_thread(self._fetch_all, symbol, days_back),
                timeout=NEWS_FETCH_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.warning(
                "fetch_news_for_symbol timed out after %.0fs; returning empty list",
                NEWS_FETCH_TIMEOUT_SECONDS,
            )
            all_news = []

        result = all_news[:20]
        if len(self._cache) >= self._cache_max:
            # Evict the oldest entries (FIFO — cache is short-TTL anyway).
            for k in list(self._cache)[: self._cache_max // 4]:
                self._cache.pop(k, None)
        self._cache[cache_key] = (result, time.time())
        return result

    async def fetch_market_news(self, days_back: int = 1) -> list[dict[str, Any]]:
        """Fetch general market news (async)."""
        import time
        cache_key = f"market_news:{days_back}"
        cached = self._cache.get(cache_key)
        if cached and time.time() - cached[1] < self._cache_ttl:
            return cached[0]

        try:
            all_news = await asyncio.wait_for(
                asyncio.to_thread(self._fetch_market_news_sync, days_back),
                timeout=NEWS_FETCH_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.warning(
                "fetch_market_news timed out after %.0fs; returning empty list",
                NEWS_FETCH_TIMEOUT_SECONDS,
            )
            all_news = []

        result = all_news[:30]
        self._cache[cache_key] = (result, time.time())
        return result

    def _fetch_all(self, symbol: str, days_back: int) -> list[dict[str, Any]]:
        """Synchronous fetching wrapper."""
        all_news = []
        all_news.extend(self._fetch_from_rss(symbol, days_back))
        all_news.extend(self._fetch_from_brsapi(symbol, days_back))
        return self._deduplicate(all_news)

    def _fetch_from_rss(self, symbol: str, days_back: int) -> list[dict[str, Any]]:
        """Fetch news from RSS feeds."""
        if not HAS_FEEDPARSER:
            logger.warning(
                "feedparser not available — RSS fetch disabled for symbol=%s; "
                "add `feedparser>=6.0,<7` to requirements.txt",
                symbol,
            )
            return []

        news_list = []
        cutoff = utc_now_naive() - timedelta(days=days_back)

        for source_name, rss_url in self.RSS_SOURCES.items():
            try:
                feed = _feedparser.parse(rss_url)
                for entry in feed.entries[:15]:
                    if not self._is_related_to_symbol(entry.get("title", ""), symbol) and \
                       not self._is_related_to_symbol(entry.get("summary", ""), symbol):
                        continue

                    pub_date = entry.get("published", "")
                    pub_dt = self._parse_date(pub_date) if pub_date else None
                    if pub_dt and pub_dt < cutoff:
                        continue

                    news_list.append({
                        "title": entry.get("title", ""),
                        "summary": entry.get("summary", "")[:300],
                        "link": entry.get("link", ""),
                        "source": source_name,
                        "published": pub_date,
                        "symbol": symbol,
                    })
            except Exception as e:
                logger.debug(f"RSS fetch error {source_name}: {e}")

        return news_list

    def _fetch_market_news_sync(self, days_back: int) -> list[dict[str, Any]]:
        """Synchronous market news fetch."""
        if not HAS_FEEDPARSER:
            logger.warning(
                "feedparser not available — RSS market-news fetch disabled; "
                "add `feedparser>=6.0,<7` to requirements.txt",
            )
            return []

        all_news = []
        cutoff = utc_now_naive() - timedelta(days=days_back)

        for source_name, rss_url in self.RSS_SOURCES.items():
            try:
                feed = _feedparser.parse(rss_url)
                for entry in feed.entries[:10]:
                    pub_date = entry.get("published", "")
                    pub_dt = self._parse_date(pub_date) if pub_date else None
                    if pub_dt and pub_dt < cutoff:
                        continue

                    all_news.append({
                        "title": entry.get("title", ""),
                        "summary": entry.get("summary", "")[:300],
                        "link": entry.get("link", ""),
                        "source": source_name,
                        "published": pub_date,
                        "symbol": None,
                    })
            except Exception as e:
                logger.debug(f"RSS fetch error {source_name}: {e}")

        return self._deduplicate(all_news)

    def _fetch_from_brsapi(self, symbol: str, days_back: int) -> list[dict[str, Any]]:
        """Fetch news through the shared, quota-aware BrsApi client."""
        if not self._brsapi_key:
            return []

        try:
            # ``_fetch_all`` runs in ``asyncio.to_thread``. Running the small
            # async client lifecycle inside that worker keeps the public
            # NewsFetcher API synchronous without creating a direct HTTP path.
            return asyncio.run(self._fetch_from_brsapi_async(symbol, days_back))
        except Exception as e:
            logger.debug(f"BrsApi news error: {e}")

        return []

    async def _fetch_from_brsapi_async(
        self, symbol: str, days_back: int
    ) -> list[dict[str, Any]]:
        client = BrsApiClient(api_key=self._brsapi_key)
        await client.start()
        try:
            result = await client.fetch(
                BRSAPI_NEWS_ENDPOINT,
                params={"l18": symbol, "days": str(days_back)},
            )
            if not result.success or result.value is None:
                logger.debug(
                    "BrsApi news unavailable: %s (%s)",
                    result.error,
                    result.error_code,
                )
                return []

            data = result.value.data
            if not isinstance(data, list):
                return []
            return [
                {
                    "title": item.get("title", ""),
                    "summary": item.get("body", item.get("summary", ""))[:300],
                    "link": item.get("link", ""),
                    "source": "BrsApi",
                    "published": item.get("date", item.get("published", "")),
                    "symbol": symbol,
                }
                for item in data
                if isinstance(item, dict)
            ]
        finally:
            await client.stop()

    @staticmethod
    def _is_related_to_symbol(text: str, symbol: str) -> bool:
        if not text or not symbol:
            return False
        return symbol.lower() in text.lower()

    @staticmethod
    def _parse_date(date_string: str) -> datetime | None:
        formats = [
            "%a, %d %b %Y %H:%M:%S %z",
            "%a, %d %b %Y %H:%M:%S GMT",
            "%Y-%m-%dT%H:%M:%S.%fZ",
            "%Y-%m-%d %H:%M:%S",
            "%d %b %Y %H:%M:%S",
        ]
        for fmt in formats:
            try:
                return datetime.strptime(date_string, fmt)
            except (ValueError, TypeError):
                continue
        return None

    @staticmethod
    def _deduplicate(news_list: list[dict]) -> list[dict]:
        seen = set()
        unique = []
        for item in news_list:
            title = item.get("title", "").strip()
            if title and title not in seen:
                seen.add(title)
                unique.append(item)
        return unique
