"""Pydantic data models for SceneFinder retrieval, filtering, and API responses."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class PlatformStatus(str, Enum):
    """Independent execution status for a discovery platform."""

    SUCCESS = "success"
    NO_RESULTS = "no_results"
    PARTIAL_RESULTS = "partial_results"
    MISSING_CREDENTIALS = "missing_credentials"
    BUDGET_EXHAUSTED = "budget_exhausted"
    RATE_LIMITED = "rate_limited"
    ACCESS_RESTRICTED = "access_restricted"
    TIMEOUT = "timeout"
    PROVIDER_ERROR = "provider_error"
    UNSUPPORTED = "unsupported"


class YouTubeResult(BaseModel):
    """Normalized YouTube scenepack candidate."""

    video_id: str
    url: str
    title: str
    description: str | None = None
    channel_name: str | None = None
    thumbnail_url: str | None = None
    duration_seconds: int | None = None
    duration_formatted: str | None = None
    definition: Literal["hd", "sd"] | None = None
    claimed_quality: list[str] = Field(default_factory=list)
    published_at: str | None = None
    view_count: int | None = None
    matched_queries: list[str] = Field(default_factory=list)
    relevance_score: float = 0.0
    match_reasons: list[str] = Field(default_factory=list)
    retrieved_at: str


class InstagramResult(BaseModel):
    """Normalized Instagram scenepack post or reel candidate."""

    media_id: str
    url: str
    content_type: Literal["post", "reel"]
    caption: str | None = None
    source_title: str | None = None
    verification_status: Literal["verified_api", "unverified_search_index"] = (
        "unverified_search_index"
    )
    matched_hashtag: str | None = None
    matched_queries: list[str] = Field(default_factory=list)
    provider: str
    published_at: str | None = None
    relevance_score: float = 0.0
    match_reasons: list[str] = Field(default_factory=list)
    retrieved_at: str


class ManualSearchAid(BaseModel):
    """Separately labeled manual Instagram hashtag lookup link (never mixed into results)."""

    hashtag: str
    url: str


class YouTubePlatformResponse(BaseModel):
    """YouTube section of the /api/search response."""

    status: PlatformStatus
    provider: str = "youtube_data_api_v3"
    message: str | None = None
    raw_count: int = 0
    unique_count: int = 0
    filtered_count: int = 0
    execution_time_ms: float = 0.0
    queries_executed: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    results: list[YouTubeResult] = Field(default_factory=list)


class InstagramPlatformResponse(BaseModel):
    """Instagram section of the /api/search response."""

    status: PlatformStatus
    provider: str
    message: str | None = None
    raw_count: int = 0
    unique_count: int = 0
    filtered_count: int = 0
    execution_time_ms: float = 0.0
    queries_executed: list[str] = Field(default_factory=list)
    hashtags_used: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    results: list[InstagramResult] = Field(default_factory=list)
    manual_search_aids: list[ManualSearchAid] = Field(default_factory=list)


class SearchResponse(BaseModel):
    """Top-level response for GET /api/search."""

    query: str
    normalized_query: str
    cached: bool = False
    execution_time_ms: float = 0.0
    youtube: YouTubePlatformResponse
    instagram: InstagramPlatformResponse
    warnings: list[str] = Field(default_factory=list)
    notice: str = (
        "SceneFinder links to original public content on YouTube and Instagram. "
        "Users are responsible for verifying copyright and obtaining permissions before reusing footage."
    )


class ProviderHealth(BaseModel):
    """Non-secret configuration status for a single provider."""

    configured: bool
    provider: str
    notes: str | None = None


class HealthResponse(BaseModel):
    """Response for GET /api/health without exposing secrets."""

    status: Literal["ok", "degraded"]
    app_env: str
    cache_enabled: bool
    youtube: ProviderHealth
    instagram: ProviderHealth
    tmdb: ProviderHealth | None = None
    gemini: ProviderHealth | None = None
