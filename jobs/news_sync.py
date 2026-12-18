from __future__ import annotations

from typing import Any

from core.database import get_session
from core.logging import get_logger
from core.result import Result
from services.news_ingestion import NewsIngestionService

logger = get_logger(__name__)


class NewsSyncJob:
    """Backward-compatible adapter to ``NewsIngestionService``."""

    async def execute(self, payload: dict[str, Any]) -> Result[dict[str, Any]]:
        params = {
            "sources": payload.get("sources"),
            "limit": payload.get("limit", 50),
            "from_date": payload.get("from_date"),
            "to_date": payload.get("to_date"),
            "keywords": payload.get("keywords"),
            "symbols": payload.get("symbols"),
            "min_content_length": payload.get("min_content_length", 30),
            "save": payload.get("save", True),
            "skip_dedup": payload.get("skip_dedup", False),
            "skip_sentiment": payload.get("skip_sentiment", False),
            "top_n": payload.get("top_n", 15),
        }
        try:
            async for session in get_session():
                stats = await NewsIngestionService(session=session).ingest(
                    sources=params["sources"],
                    limit_per_source=max(1, int(params["limit"])),
                    from_date=params["from_date"],
                    to_date=params["to_date"],
                    keywords=params["keywords"],
                    symbols=params["symbols"],
                    min_content_length=max(0, int(params["min_content_length"])),
                    save=bool(params["save"]),
                    verbose=False,
                    skip_dedup=bool(params["skip_dedup"]),
                    skip_sentiment=bool(params["skip_sentiment"]),
                    top_n=max(0, int(params["top_n"])),
                )
                fetch_error = str(stats.get("fetch_error") or "")
                saved = int(stats.get("saved", 0) or 0)
                errors = int(stats.get("errors", 0) or 0)
                if fetch_error and saved == 0:
                    return Result.fail(f"news fetch failed: {fetch_error}", code="source_error")
                if saved == 0 and errors > 0:
                    return Result.fail(
                        f"news ingestion saved nothing ({errors} errors)",
                        code="persistence_error",
                    )
                return Result.ok(stats)
        except Exception as exc:  # noqa: BLE001 — compatibility boundary
            logger.exception("NewsSyncJob ingestion failed")
            return Result.fail(f"news ingestion failed: {exc}", code="ingestion_error")

        return Result.fail("Could not obtain DB session", code="database_unavailable")
