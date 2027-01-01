"""Search and health API endpoints for SceneFinder V1 and V2."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.config import Settings
from app.engine.normalizer import MAX_QUERY_LENGTH
from app.engine.request_budget import RequestBudget, SlidingWindowRateLimiter
from app.engine.search_service import SearchService
from app.engine.search_service_v2 import SearchServiceV2
from app.models import HealthResponse, ProviderHealth, SearchResponse
from app.models_v2 import (
    IntelligencePlan,
    RequestBudgetSummary,
    TitleResolutionResult,
    V2ExpandGroupResponse,
    V2SearchResponse,
    V2SectionSearchResponse,
)

router = APIRouter(prefix="/api", tags=["search"])


class V2PlanResponse(BaseModel):
    """Fast progressive plan response with TMDB resolution and Gemini character/duo candidates."""

    query: str
    title_resolution: TitleResolutionResult
    intelligence: IntelligencePlan
    budget: RequestBudgetSummary


def _enforce_rate_limit(request: Request) -> None:
    limiter: SlidingWindowRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    client_host = request.client.host if request.client else "unknown"
    if not limiter.allow(client_host):
        raise HTTPException(
            status_code=429,
            detail="Too many search requests. Please wait a moment before searching again.",
        )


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
    """Discover relevant YouTube and Instagram scenepacks dynamically (V1 compatible)."""
    _enforce_rate_limit(request)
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


@router.get("/v2/plan", response_model=V2PlanResponse)
async def plan_v2_search(
    request: Request,
    q: str = Query(..., description="Movie, web series, or character name"),
    tmdb_id: int | None = Query(default=None, ge=1),
    media_type: Literal["movie", "tv"] | None = Query(default=None),
    use_cache: bool = Query(default=True),
) -> V2PlanResponse:
    """Resolve TMDB title and Gemini character/duo plan for progressive UI loading."""
    _enforce_rate_limit(request)
    if len(q) > MAX_QUERY_LENGTH * 2:
        raise HTTPException(
            status_code=400,
            detail=f"Query exceeds maximum permitted length ({MAX_QUERY_LENGTH} characters).",
        )

    service_v2: SearchServiceV2 = request.app.state.search_service_v2
    settings: Settings = request.app.state.settings
    budget = RequestBudget(settings, service_v2.daily_tracker)
    try:
        resolution, plan = await service_v2.resolve_and_plan(
            q,
            tmdb_id=tmdb_id,
            media_type=media_type,
            use_cache=use_cache,
            budget=budget,
        )
        return V2PlanResponse(
            query=q,
            title_resolution=resolution,
            intelligence=plan,
            budget=budget.to_summary(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/v2/search", response_model=V2SearchResponse)
async def search_scenepacks_v2(
    request: Request,
    q: str = Query(..., description="Movie, web series, or character name"),
    tmdb_id: int | None = Query(default=None, ge=1),
    media_type: Literal["movie", "tv"] | None = Query(default=None),
    max_results: int | None = Query(default=None, ge=1, le=20),
    auto_characters: int | None = Query(default=None, ge=0, le=10),
    auto_pairs: int | None = Query(default=None, ge=0, le=6),
    use_cache: bool = Query(default=True),
    reuse_general_cache: bool = Query(default=False),
) -> V2SearchResponse:
    """Discover General, Character, and Character-Duo scenepacks dynamically."""
    _enforce_rate_limit(request)
    if len(q) > MAX_QUERY_LENGTH * 2:
        raise HTTPException(
            status_code=400,
            detail=f"Query exceeds maximum permitted length ({MAX_QUERY_LENGTH} characters).",
        )

    service_v2: SearchServiceV2 = request.app.state.search_service_v2
    try:
        return await service_v2.search(
            q,
            tmdb_id=tmdb_id,
            media_type=media_type,
            max_results=max_results,
            use_cache=use_cache,
            auto_characters=auto_characters,
            auto_pairs=auto_pairs,
            reuse_general_cache=reuse_general_cache,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/v2/expand", response_model=V2ExpandGroupResponse)
async def expand_v2_group(
    request: Request,
    q: str = Query(..., description="Original movie/series query"),
    kind: Literal["character", "duo"] = Query(...),
    target_id: str = Query(..., min_length=1, max_length=120),
    tmdb_id: int | None = Query(default=None, ge=1),
    media_type: Literal["movie", "tv"] | None = Query(default=None),
    max_results: int | None = Query(default=None, ge=1, le=20),
    use_cache: bool = Query(default=True),
) -> V2ExpandGroupResponse:
    """Retrieve scenepacks on demand for a pending character or character duo group."""
    _enforce_rate_limit(request)
    if len(q) > MAX_QUERY_LENGTH * 2:
        raise HTTPException(
            status_code=400,
            detail=f"Query exceeds maximum permitted length ({MAX_QUERY_LENGTH} characters).",
        )

    service_v2: SearchServiceV2 = request.app.state.search_service_v2
    try:
        return await service_v2.expand_group(
            q,
            kind=kind,
            target_id=target_id,
            tmdb_id=tmdb_id,
            media_type=media_type,
            max_results=max_results,
            use_cache=use_cache,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/v2/section", response_model=V2SectionSearchResponse)
async def search_v2_section(
    request: Request,
    q: str = Query(..., description="Original movie/series query"),
    scope: Literal["general", "characters", "duos"] = Query(...),
    tmdb_id: int | None = Query(default=None, ge=1),
    media_type: Literal["movie", "tv"] | None = Query(default=None),
    max_results: int | None = Query(default=None, ge=1, le=20),
    max_groups: int | None = Query(default=None, ge=1, le=10),
    use_cache: bool = Query(default=True),
) -> V2SectionSearchResponse:
    """Execute independent on-demand retrieval for General, Characters, or Duos only."""
    _enforce_rate_limit(request)
    if len(q) > MAX_QUERY_LENGTH * 2:
        raise HTTPException(
            status_code=400,
            detail=f"Query exceeds maximum permitted length ({MAX_QUERY_LENGTH} characters).",
        )

    service_v2: SearchServiceV2 = request.app.state.search_service_v2
    try:
        return await service_v2.search_section(
            q,
            scope=scope,
            tmdb_id=tmdb_id,
            media_type=media_type,
            max_results=max_results,
            max_groups=max_groups,
            use_cache=use_cache,
        )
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

    tmdb_ok = settings.tmdb_configured
    gemini_ok = settings.gemini_configured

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
        tmdb=ProviderHealth(
            configured=tmdb_ok,
            provider="tmdb_api_v3",
            notes=(
                "Configured via TMDB_API_KEY."
                if tmdb_ok
                else "TMDB_API_KEY is not set; character discovery disabled."
            ),
        ),
        gemini=ProviderHealth(
            configured=gemini_ok,
            provider=settings.gemini_model,
            notes=(
                f"Configured via GEMINI_API_KEY (model: {settings.gemini_model})."
                if gemini_ok
                else "GEMINI_API_KEY is not set; duo recommendations disabled."
            ),
        ),
    )
