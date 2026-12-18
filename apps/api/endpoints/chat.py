"""Chat API endpoint — Uses the 20-level ChatEngine for intelligent responses.

Integrates with all services: stock assistant, screener, news, market,
watchlist, alerts, portfolio, and ML.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from apps.api.dependencies import (
    current_user_id,
    get_brsapi_query_service,
    get_current_user,
    get_market_service,
    get_news_service,
    get_tenant_context,
    get_watchlist_service,
    require_roles,
)
from core.logging import get_logger
from product_platform.tenancy.context import TenantContext
from schemas.common.responses import ApiResponse
from services.ai.provider import build_ai_provider
from services.chat.chat_engine import ChatEngine

logger = get_logger(__name__)
router = APIRouter()


class ChatRequest(BaseModel):
    message: str


class ChatResponse(BaseModel):
    text: str
    type: str = "text"
    suggestions: list[str] = []
    link: str | None = None
    link_label: str | None = None
    data: dict[str, Any] | None = None
    sentiment: dict[str, Any] | None = None
    ai_provider: str = "local"


# ── ChatEngine singleton (lazy, per-request) ──────────────────────

_engine: ChatEngine | None = None


async def get_chat_engine(
    market_service=Depends(get_market_service),
    brsapi=Depends(get_brsapi_query_service),
    news_service=Depends(get_news_service),
    watchlist_service=Depends(get_watchlist_service),
    context: TenantContext = Depends(get_tenant_context),
) -> ChatEngine:
    """Create a request-scoped ChatEngine with all dependencies injected.

    The watchlist service carries the authenticated user's tenant scope. A
    process-wide singleton would retain the first request's service/session and
    could expose one user's watchlist to a later request.
    """
    global _engine
    # Lazy-import the stock assistant
    try:
        from services.stock_assistant_service import StockAssistantService
        stock_assistant = StockAssistantService(brsapi_service=brsapi)
    except Exception as e:
        logger.warning("StockAssistantService unavailable: %s", e)
        stock_assistant = None

    # Lazy-import screener service (needed by UnifiedAssistantService)
    try:
        from services.screener_service import ScreenerService
        screener_service = ScreenerService()
    except Exception as e:
        logger.warning("ScreenerService unavailable: %s", e)
        screener_service = None

    # Lazy-import the unified assistant
    try:
        from services.unified_assistant_service import UnifiedAssistantService
        unified_assistant = UnifiedAssistantService(
            brsapi_service=brsapi,
            market_service=market_service,
            watchlist_service=watchlist_service,
            screener_service=screener_service,
            tenant_id=context.tenant_id,
        )
    except Exception as e:
        logger.warning("UnifiedAssistantService unavailable: %s", e)
        unified_assistant = None

    # Lazy-import smart money service
    try:
        from services.smart_money_service import SmartMoneyService
        smart_money_service = SmartMoneyService()
    except Exception as e:
        logger.warning("SmartMoneyService unavailable: %s", e)
        smart_money_service = None

    _engine = ChatEngine(
        stock_assistant=stock_assistant,
        unified_assistant=unified_assistant,
        screener_service=screener_service,
        smart_money_service=smart_money_service,
        market_service=market_service,
        news_service=news_service,
        watchlist_service=watchlist_service,
        brsapi_service=brsapi,
        brsapi_key=None,  # Will be read from env/config
        tenant_id=context.tenant_id,
    )
    logger.info("ChatEngine initialized with request-scoped services")

    return _engine


@router.post("", summary="AI Chatbot (20-Level Engine)",
             description="Intelligent conversational assistant for capital market analysis")
async def chat(
    body: ChatRequest,
    current_user: dict[str, Any] = Depends(get_current_user),
    engine: ChatEngine = Depends(get_chat_engine),
) -> ApiResponse[ChatResponse]:
    """Process a chat message through the 20-level conversational engine."""
    try:
        msg = body.message.strip()
        if not msg:
            return ApiResponse[ChatResponse](
                success=True,
                data=ChatResponse(
                    text="سلام! 👋 چطور می‌توانم کمک کنم؟",
                    type="greeting",
                    suggestions=[
                        "تحلیل فولاد",
                        "بهترین سهم‌ها",
                        "خلاصه بازار",
                        "قیمت طلا",
                    ],
                ),
            )

        # Process through the 20-level engine
        result = await engine.process(
            user_id=current_user_id(current_user),
            message=msg,
        )

        # Map result to response
        response = ChatResponse(
            text=result.get("text", ""),
            type=result.get("type", "text"),
            suggestions=result.get("suggestions", []),
            data=result.get("data"),
            sentiment=result.get("sentiment"),
                ai_provider=build_ai_provider().name,
        )

        # Handle actions/links
        actions = result.get("actions", [])
        if actions:
            for action in actions:
                if action.get("type") in ("link", "navigate"):
                    response.link = action.get("url", action.get("link"))
                    response.link_label = action.get("label")
                    break

        # Handle navigation
        nav_link = result.get("link")
        if nav_link:
            response.link = nav_link
            response.link_label = result.get("link_label", "🔗 برو به صفحه")

        return ApiResponse[ChatResponse](success=True, data=response)

    except Exception as exc:
        logger.exception("Chat error: %s", exc)
        return ApiResponse[ChatResponse](
            success=False,
            data=ChatResponse(
                text="⚠️ خطایی رخ داد. لطفاً دوباره تلاش کنید.",
                type="error",
            ),
        )


@router.post("/feedback", summary="Submit feedback on chat response",
             description="Help the system learn from user feedback")
async def chat_feedback(
    query: str,
    response_text: str,
    rating: int = 3,
    feedback_text: str = "",
    current_user: dict[str, Any] = Depends(get_current_user),
    engine: ChatEngine = Depends(get_chat_engine),
    context: TenantContext = Depends(get_tenant_context),
) -> ApiResponse[ChatResponse]:
    """Submit feedback for learning (Level 19)."""
    try:
        # Prefer the request-scoped engine.  The global fallback keeps direct
        # legacy callers working, but is never selected for a real FastAPI
        # request because Depends(get_chat_engine) returns the request engine.
        active_engine = engine if hasattr(engine, "_learning") else _engine
        if active_engine:
            tenant_id = getattr(context, "tenant_id", None)
            active_engine._learning.record_feedback(
                user_id=current_user_id(current_user),
                query=query,
                response=response_text,
                rating=max(1, min(5, rating)),
                feedback_text=feedback_text,
                tenant_id=tenant_id,
            )
            return ApiResponse[ChatResponse](
                success=True,
                data=ChatResponse(text="✅ بازخورد شما ثبت شد. متشکرم! 🙏"),
            )
    except Exception as e:
        logger.warning("Feedback error: %s", e)

    return ApiResponse[ChatResponse](
        success=False,
        data=ChatResponse(text="⚠️ خطا در ثبت بازخورد."),
    )


@router.get(
    "/stats",
    summary="Chat engine learning statistics",
    description="View learning statistics for the chat system",
    dependencies=[Depends(require_roles("admin"))],
)
async def chat_stats(
    engine: ChatEngine | None = Depends(get_chat_engine),
) -> ApiResponse[dict[str, Any]]:
    """Get learning stats from the engine."""
    # HTTP requests receive a tenant-bound engine.  The global fallback only
    # preserves direct legacy callers that invoke this function without DI.
    active_engine = engine if hasattr(engine, "_learning") else _engine
    if active_engine:
        try:
            stats = active_engine._learning.get_stats()
            return ApiResponse[dict[str, Any]](
                success=True,
                data=stats,
            )
        except Exception as e:
            logger.warning("Stats error: %s", e)

    return ApiResponse[dict[str, Any]](
        success=False,
        data={},
    )
