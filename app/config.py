"""Configuration management for SceneFinder using pydantic-settings."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    log_level: str = "INFO"

    # YouTube Data API v3
    youtube_api_key: str = ""
    youtube_max_queries_per_search: int = Field(default=2, ge=1, le=5)
    youtube_results_per_query: int = Field(default=15, ge=1, le=50)

    # Instagram Provider Selection
    instagram_provider: Literal["auto", "serper", "tavily", "brave", "meta_graph"] = "auto"
    instagram_max_queries_per_search: int = Field(default=3, ge=1, le=6)
    instagram_results_per_query: int = Field(default=10, ge=1, le=20)

    # Web Search API Keys (for Instagram public index discovery)
    serper_api_key: str = ""
    tavily_api_key: str = ""
    brave_api_key: str = ""

    # Official Meta Graph API (Instagram Hashtag Search)
    instagram_access_token: str = ""
    instagram_business_account_id: str = ""
    meta_graph_api_version: str = "v22.0"

    # TMDB Intelligence Source (V2)
    tmdb_api_key: str = ""
    tmdb_base_url: str = "https://api.tmdb.org/3"
    tmdb_language: str = "en-US"
    tmdb_max_cast_candidates: int = Field(default=30, ge=5, le=60)

    # Google Gemini Intelligence Layer (V2)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.1-flash-lite"
    gemini_max_characters: int = Field(default=10, ge=3, le=15)
    gemini_max_pairs: int = Field(default=5, ge=1, le=8)

    # Engine, HTTP, and Cache
    default_max_results_per_platform: int = Field(default=15, ge=1, le=50)
    http_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    http_max_retries: int = Field(default=2, ge=0, le=5)
    max_concurrent_requests: int = Field(default=6, ge=1, le=20)
    cache_enabled: bool = True
    cache_db_path: str = "data/scenefinder_cache.db"
    cache_ttl_seconds: int = Field(default=1800, ge=0, le=86400)
    analysis_cache_ttl_seconds: int = Field(default=604800, ge=0, le=2592000)

    # V2 Progressive Retrieval & Quota Optimization
    v2_initial_youtube_budget: int = Field(default=8, ge=2, le=25)
    v2_initial_serper_budget: int = Field(default=10, ge=2, le=40)
    v2_auto_search_characters: int = Field(default=4, ge=0, le=10)
    v2_auto_search_pairs: int = Field(default=2, ge=0, le=6)
    v2_group_max_results: int = Field(default=8, ge=1, le=20)
    v2_daily_youtube_limit: int = Field(default=90, ge=10, le=10000)
    v2_daily_serper_limit: int = Field(default=200, ge=10, le=10000)
    v2_rate_limit_per_minute: int = Field(default=30, ge=1, le=600)

    @property
    def youtube_configured(self) -> bool:
        return bool(self.youtube_api_key.strip())

    @property
    def serper_configured(self) -> bool:
        return bool(self.serper_api_key.strip())

    @property
    def tavily_configured(self) -> bool:
        return bool(self.tavily_api_key.strip())

    @property
    def brave_configured(self) -> bool:
        return bool(self.brave_api_key.strip())

    @property
    def meta_graph_configured(self) -> bool:
        return bool(
            self.instagram_access_token.strip()
            and self.instagram_business_account_id.strip()
        )

    @property
    def tmdb_configured(self) -> bool:
        return bool(self.tmdb_api_key.strip())

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key.strip())

    def resolve_instagram_provider_name(self) -> str:
        """Resolve effective Instagram provider based on config and available keys."""
        if self.instagram_provider != "auto":
            return self.instagram_provider
        if self.meta_graph_configured:
            return "meta_graph"
        if self.serper_configured:
            return "serper"
        if self.tavily_configured:
            return "tavily"
        if self.brave_configured:
            return "brave"
        return "unconfigured"

    def cache_db_resolved_path(self) -> Path:
        return Path(self.cache_db_path)


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
