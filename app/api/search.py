"""Search and health API endpoints for SceneFinder."""

from fastapi import APIRouter, HTTPException, Query, Request

from app.config import Settings
from app.engine.normalizer import MAX_QUERY_LENGTH
from app.engine.search_service import SearchService
from app.models import HealthResponse, ProviderHealth, SearchResponse

router = APIRouter(prefix="/api", tags=["search"])


@router.get("/search", response_model=SearchResponse)
async def search_scenepacks(
    request: Request,
    q: str = Query(..., description="Movie, web series, or character name"),
    max_results: int | None = Query(
        default=None,
        ge=1,
        le=50,
        description="Maximum results to return per platform",
    ),
    use_cache: bool = Query(
        default=True,
        description="Whether cached results may be used",
    ),
) -> SearchResponse:
    """Discover relevant YouTube and Instagram scenepacks dynamically."""
    if len(q) > MAX_QUERY_LENGTH * 2:
        raise HTTPException(
            status_code=400,
            detail=f"Query exceeds maximum permitted length ({MAX_QUERY_LENGTH} characters).",
        )

    service: SearchService = request.app.state.search_service
    try:
        return await service.search(q, max_results=max_results, use_cache=use_cache)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> HealthResponse:
    """Report application and provider configuration status without exposing secrets."""
    settings: Settings = request.app.state.settings
    yt_ok = settings.youtube_configured
    ig_provider = settings.resolve_instagram_provider_name()
    ig_ok = False
    ig_notes = None

    if ig_provider == "meta_graph":
        ig_ok = settings.meta_graph_configured
        ig_notes = "Official Meta Graph Hashtag Search (30 unique hashtags / 7-day rolling limit)."
    elif ig_provider == "serper":
        ig_ok = settings.serper_configured
        ig_notes = "Serper Google Search index discovery for public Instagram permalinks."
    elif ig_provider == "tavily":
        ig_ok = settings.tavily_configured
        ig_notes = "Tavily web search index discovery for public Instagram permalinks."
    elif ig_provider == "brave":
        ig_ok = settings.brave_configured
        ig_notes = "Brave Search index discovery for public Instagram permalinks."
    else:
        ig_notes = (
            "No Instagram retrieval credentials configured. "
            "Set SERPER_API_KEY, TAVILY_API_KEY, BRAVE_API_KEY, or Meta Graph API credentials."
        )

    overall = "ok" if (yt_ok or ig_ok) else "degraded"
    return HealthResponse(
        status=overall,
        app_env=settings.app_env,
        cache_enabled=settings.cache_enabled,
        youtube=ProviderHealth(
            configured=yt_ok,
            provider="youtube_data_api_v3",
            notes=(
                "Configured via YOUTUBE_API_KEY."
                if yt_ok
                else "YOUTUBE_API_KEY is not set."
            ),
        ),
        instagram=ProviderHealth(
            configured=ig_ok,
            provider=ig_provider,
            notes=ig_notes,
        ),
    )
