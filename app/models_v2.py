"""Pydantic data models for SceneFinder V2 (TMDB, Gemini, Search Planning, and Progressive API)."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from app.models import InstagramPlatformResponse, PlatformStatus, YouTubePlatformResponse


class GroupSearchStatus(str, Enum):
    """Execution status of a character or character-duo group."""

    RESULTS_FOUND = "results_found"
    PARTIAL_RESULTS = "partial_results"
    NO_RELEVANT_RESULTS = "no_relevant_results"
    PENDING = "pending"  # Deferred / not yet searched due to budget or progressive loading
    LOADING = "loading"
    BUDGET_EXHAUSTED = "budget_exhausted"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    QUOTA_EXHAUSTED = "quota_exhausted"


class TmdbSearchCandidate(BaseModel):
    """A candidate movie or television series returned by TMDB search."""

    tmdb_id: int
    media_type: Literal["movie", "tv"]
    title: str
    original_title: str | None = None
    release_year: int | None = None
    overview: str | None = None
    original_language: str | None = None
    popularity: float = 0.0
    vote_count: int = 0
    poster_url: str | None = None
    match_score: float = 0.0


class TmdbCharacter(BaseModel):
    """Normalized factual character record extracted from TMDB credits."""

    character_id: str
    name: str
    aliases_from_credits: list[str] = Field(default_factory=list)
    actor_name: str | None = None
    cast_order: int = 999
    episode_count: int | None = None
    profile_url: str | None = None
    importance_score: float = 0.0


class TmdbMediaDetails(BaseModel):
    """Normalized TMDB movie or series details with factual cast and alternative titles."""

    tmdb_id: int
    media_type: Literal["movie", "tv"]
    title: str
    original_title: str | None = None
    alternative_titles: list[str] = Field(default_factory=list)
    release_year: int | None = None
    original_language: str | None = None
    overview: str | None = None
    number_of_seasons: int | None = None
    poster_url: str | None = None
    characters: list[TmdbCharacter] = Field(default_factory=list)


class TitleResolutionResult(BaseModel):
    """Outcome of resolving a user query against TMDB."""

    status: Literal[
        "resolved",
        "ambiguous",
        "not_found",
        "missing_credentials",
        "provider_error",
        "rate_limited",
        "timeout",
    ]
    resolved_media: TmdbMediaDetails | None = None
    candidates: list[TmdbSearchCandidate] = Field(default_factory=list)
    message: str | None = None
    tmdb_requests: int = 0
    cached: bool = False


class GeminiCharacterSelection(BaseModel):
    """Structured character item validated from Gemini output against TMDB cast."""

    character_id: str
    aliases: list[str] = Field(default_factory=list)
    search_names: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)
    priority: int = Field(default=1, ge=1, le=20)
    is_ambiguous_name: bool = False


class GeminiCharacterPair(BaseModel):
    """Structured character pair item validated from Gemini output."""

    character_a_id: str
    character_b_id: str
    relationship_type: str = "dynamic_pair"
    priority: int = Field(default=1, ge=1, le=20)
    reason: str = ""
    pair_aliases: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)


class GeminiAnalysisOutput(BaseModel):
    """Strict Pydantic schema for Gemini structured character & pair analysis."""

    series_abbreviations: list[str] = Field(default_factory=list)
    characters: list[GeminiCharacterSelection] = Field(default_factory=list)
    character_pairs: list[GeminiCharacterPair] = Field(default_factory=list)


class CharacterProfile(BaseModel):
    """Validated character ready for search planning and UI display."""

    character_id: str
    name: str
    actor_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    search_names: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)
    is_ambiguous_name: bool = False
    priority: int = 1
    cast_order: int = 999
    episode_count: int | None = None
    profile_url: str | None = None


class CharacterPairProfile(BaseModel):
    """Validated meaningful character pair ready for search planning and UI display."""

    pair_id: str
    character_a_id: str
    character_b_id: str
    character_a_name: str
    character_b_name: str
    display_name: str
    relationship_type: str = "dynamic_pair"
    priority: int = 1
    pair_aliases: list[str] = Field(default_factory=list)
    hashtags: list[str] = Field(default_factory=list)


class IntelligencePlan(BaseModel):
    """Complete title + character + duo plan produced by TMDB + Gemini (or fallback)."""

    analysis_source: Literal["tmdb_gemini", "tmdb_fallback", "keyword_only"]
    gemini_status: str
    gemini_model: str | None = None
    gemini_requests: int = 0
    analysis_cached: bool = False
    characters: list[CharacterProfile] = Field(default_factory=list)
    pairs: list[CharacterPairProfile] = Field(default_factory=list)
    series_abbreviations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CharacterGroupResult(BaseModel):
    """Scenepack results for a single discovered character."""

    character: CharacterProfile
    group_status: GroupSearchStatus
    message: str | None = None
    cached: bool = False
    execution_time_ms: float = 0.0
    youtube: YouTubePlatformResponse
    instagram: InstagramPlatformResponse


class DuoGroupResult(BaseModel):
    """Scenepack results for a single discovered character pair."""

    pair: CharacterPairProfile
    group_status: GroupSearchStatus
    message: str | None = None
    cached: bool = False
    execution_time_ms: float = 0.0
    youtube: YouTubePlatformResponse
    instagram: InstagramPlatformResponse


class RequestBudgetSummary(BaseModel):
    """Transparent upstream API consumption & budget accounting."""

    tmdb_requests: int = 0
    gemini_requests: int = 0
    youtube_search_requests: int = 0
    youtube_video_detail_requests: int = 0
    serper_requests: int = 0
    youtube_budget_limit: int = 0
    serper_budget_limit: int = 0
    youtube_budget_exhausted: bool = False
    serper_budget_exhausted: bool = False
    youtube_exhaustion_source: Literal[
        "none", "search_budget", "daily_limit", "upstream_provider"
    ] = "none"
    serper_exhaustion_source: Literal[
        "none", "search_budget", "daily_limit", "upstream_provider"
    ] = "none"
    daily_youtube_used: int = 0
    daily_youtube_limit: int = 0
    daily_serper_used: int = 0
    daily_serper_limit: int = 0


class V2GeneralSection(BaseModel):
    """Section 1: General movie/series scenepacks."""

    status: PlatformStatus
    cached: bool = False
    execution_time_ms: float = 0.0
    youtube: YouTubePlatformResponse
    instagram: InstagramPlatformResponse


class V2CharactersSection(BaseModel):
    """Section 2: Character scenepacks grouped by discovered characters."""

    status: str
    total_discovered: int = 0
    searched_count: int = 0
    pending_count: int = 0
    execution_time_ms: float = 0.0
    groups: list[CharacterGroupResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class V2DuosSection(BaseModel):
    """Section 3: Character duo scenepacks grouped by discovered meaningful pairs."""

    status: str
    total_discovered: int = 0
    searched_count: int = 0
    pending_count: int = 0
    execution_time_ms: float = 0.0
    groups: list[DuoGroupResult] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class V2SearchResponse(BaseModel):
    """Complete SceneFinder V2 three-section search response."""

    query: str
    normalized_query: str
    execution_time_ms: float = 0.0
    title_resolution: TitleResolutionResult
    intelligence: IntelligencePlan
    general: V2GeneralSection
    characters: V2CharactersSection
    duos: V2DuosSection
    budget: RequestBudgetSummary
    warnings: list[str] = Field(default_factory=list)
    attribution: str = (
        "This product uses the TMDB API but is not endorsed or certified by TMDB."
    )
    notice: str = (
        "SceneFinder links to original public content on YouTube and Instagram. "
        "Users are responsible for verifying copyright and obtaining permissions before reusing footage."
    )


class V2ExpandGroupResponse(BaseModel):
    """On-demand progressive retrieval response for a pending character or duo group."""

    kind: Literal["character", "duo"]
    media_key: str
    group: CharacterGroupResult | DuoGroupResult
    budget: RequestBudgetSummary


class V2SectionSearchResponse(BaseModel):
    """On-demand independent section retrieval response (General, Characters, or Duos)."""

    query: str
    normalized_query: str
    scope: Literal["general", "characters", "duos"]
    media_key: str
    execution_time_ms: float = 0.0
    general: V2GeneralSection | None = None
    characters: V2CharactersSection | None = None
    duos: V2DuosSection | None = None
    budget: RequestBudgetSummary
    warnings: list[str] = Field(default_factory=list)
