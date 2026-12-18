from __future__ import annotations

from typing import Any

from core.database import get_session
from core.logging import get_logger
from core.result import Result
from services.news_ingestion import NewsIngestionService

logger = get_logger(__name__)


class NewsFlow:
    """Compatibility orchestration entrypoint for the real news pipeline.

    The scheduler uses ``NewsIngestionJob`` directly, but older callers still
    reach this flow. Keeping both entrypoints on the same ingestion service
    prevents a silent no-op when those callers are used.
    """

    async def run(self, context: Any) -> Result[dict[str, Any]]:
        return await _run_ingestion(_context_params(context))


def _context_params(context: Any) -> dict[str, Any]:
    """Read both legacy dict payloads and the current JobContext shape."""
    if hasattr(context, "get_param"):
        return {
            key: context.get_param(key, default)
            for key, default in _DEFAULTS.items()
        }
    if isinstance(context, dict):
        nested = context.get("params")
        source = nested if isinstance(nested, dict) else context
        return {key: source.get(key, default) for key, default in _DEFAULTS.items()}
    return dict(_DEFAULTS)


_DEFAULTS: dict[str, Any] = {
    "sources": None,
    "limit": 50,
    "from_date": None,
    "to_date": None,
    "keywords": None,
    "symbols": None,
    "min_content_length": 30,
    "save": True,
    "skip_dedup": False,
    "skip_sentiment": False,
    "top_n": 15,
}


async def _run_ingestion(params: dict[str, Any]) -> Result[dict[str, Any]]:
    session_obtained = False
    stats: dict[str, Any] | None = None
    try:
        async for session in get_session():
            session_obtained = True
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
            break
    except Exception as exc:  # noqa: BLE001 — compatibility boundary
        logger.exception("NewsFlow ingestion failed")
        return Result.fail(f"news ingestion failed: {exc}", code="ingestion_error")

    if not session_obtained or stats is None:
        return Result.fail("Could not obtain DB session", code="database_unavailable")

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
