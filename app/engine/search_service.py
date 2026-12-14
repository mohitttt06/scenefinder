"""Core async search orchestration combining providers, filtering, ranking, dedup, and caching."""

import asyncio
import time

import httpx

from app.config import Settings
from app.engine.deduplication import (
    deduplicate_instagram_results,
    deduplicate_youtube_results,
)
from app.engine.query_generator import GeneratedQueries, generate_queries
from app.engine.ranking import rank_instagram_results, rank_youtube_results
from app.engine.relevance import filter_instagram_results, filter_youtube_results
from app.models import (
    InstagramPlatformResponse,
    PlatformStatus,
    SearchResponse,
    YouTubePlatformResponse,
)
from app.providers.instagram import InstagramProviderRouter, build_manual_search_aids
from app.providers.youtube import YouTubeProvider
from app.storage.cache import SQLiteSearchCache


class SearchService:
    """Coordinates concurrent YouTube and Instagram scenepack discovery."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        cache: SQLiteSearchCache | None = None,
    ) -> None:
        self.settings = settings
        self._external_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self.youtube_provider = YouTubeProvider(settings)
        self.instagram_router = InstagramProviderRouter(settings)
        self.cache = cache or (
            SQLiteSearchCache(settings.cache_db_resolved_path(), settings.cache_ttl_seconds)
            if settings.cache_enabled
            else None
        )

    def _get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None or self._owned_client.is_closed:
            limits = httpx.Limits(
                max_connections=max(10, self.settings.max_concurrent_requests * 2),
                max_keepalive_connections=max(5, self.settings.max_concurrent_requests),
            )
            timeout = httpx.Timeout(self.settings.http_timeout_seconds)
            self._owned_client = httpx.AsyncClient(
                timeout=timeout,
                limits=limits,
                follow_redirects=False,
                headers={"User-Agent": "SceneFinder/1.0 (+local-discovery-engine)"},
            )
        return self._owned_client

    async def close(self) -> None:
        if self._owned_client is not None and not self._owned_client.is_closed:
            await self._owned_client.aclose()

    async def _run_youtube(
        self,
        client: httpx.AsyncClient,
        queries: GeneratedQueries,
        max_results: int,
        semaphore: asyncio.Semaphore,
        use_cache: bool,
    ) -> tuple[YouTubePlatformResponse, bool]:
        cache_key = None
        if use_cache and self.cache is not None:
            cache_key = SQLiteSearchCache.make_key(
                "youtube",
                queries.normalized_query,
                max_results,
                self.youtube_provider.provider_name,
            )
            cached_data = self.cache.get(cache_key)
            if cached_data is not None:
                return YouTubePlatformResponse.model_validate(cached_data), True

        raw_outcome = await self.youtube_provider.search(client, queries, semaphore)
        deduped = deduplicate_youtube_results(raw_outcome.items)
        filtered = filter_youtube_results(deduped, queries.normalized_query)
        ranked = rank_youtube_results(filtered, max_results)

        status = raw_outcome.status
        message = raw_outcome.message
        if status in (PlatformStatus.SUCCESS, PlatformStatus.PARTIAL_RESULTS) and not ranked:
            status = PlatformStatus.NO_RESULTS
            message = (
                "Videos were retrieved from YouTube, but none met scenepack relevance criteria."
            )

        response = YouTubePlatformResponse(
            status=status,
            provider=raw_outcome.provider,
            message=message,
            raw_count=raw_outcome.raw_count,
            unique_count=len(deduped),
            filtered_count=len(filtered),
            execution_time_ms=raw_outcome.execution_time_ms,
            queries_executed=raw_outcome.queries_executed,
            warnings=raw_outcome.warnings,
            results=ranked,
        )

        if use_cache and self.cache is not None and cache_key is not None:
            self.cache.set(cache_key, "youtube", response.status, response.model_dump())

        return response, False

    async def _run_instagram(
        self,
        client: httpx.AsyncClient,
        queries: GeneratedQueries,
        max_results: int,
        semaphore: asyncio.Semaphore,
        use_cache: bool,
    ) -> tuple[InstagramPlatformResponse, bool]:
        provider_name = self.settings.resolve_instagram_provider_name()
        manual_aids = build_manual_search_aids(queries.instagram_hashtags)

        cache_key = None
        if use_cache and self.cache is not None and provider_name != "unconfigured":
            cache_key = SQLiteSearchCache.make_key(
                "instagram",
                queries.normalized_query,
                max_results,
                provider_name,
            )
            cached_data = self.cache.get(cache_key)
            if cached_data is not None:
                return InstagramPlatformResponse.model_validate(cached_data), True

        raw_outcome = await self.instagram_router.search(client, queries, semaphore)
        deduped = deduplicate_instagram_results(raw_outcome.items)
        filtered = filter_instagram_results(deduped, queries.normalized_query)
        ranked = rank_instagram_results(filtered, max_results)

        status = raw_outcome.status
        message = raw_outcome.message
        if status in (PlatformStatus.SUCCESS, PlatformStatus.PARTIAL_RESULTS) and not ranked:
            status = PlatformStatus.NO_RESULTS
            message = (
                "Instagram permalinks were retrieved, but none met scenepack relevance criteria."
            )

        response = InstagramPlatformResponse(
            status=status,
            provider=raw_outcome.provider,
            message=message,
            raw_count=raw_outcome.raw_count,
            unique_count=len(deduped),
            filtered_count=len(filtered),
            execution_time_ms=raw_outcome.execution_time_ms,
            queries_executed=raw_outcome.queries_executed,
            hashtags_used=raw_outcome.hashtags_used or queries.instagram_hashtags,
            warnings=raw_outcome.warnings,
            results=ranked,
            manual_search_aids=manual_aids,
        )

        if use_cache and self.cache is not None and cache_key is not None:
            self.cache.set(cache_key, "instagram", response.status, response.model_dump())

        return response, False

    async def search(
        self,
        raw_query: str,
        *,
        max_results: int | None = None,
        use_cache: bool = True,
    ) -> SearchResponse:
        """Execute concurrent YouTube + Instagram scenepack discovery."""
        started = time.perf_counter()
        limit = max_results or self.settings.default_max_results_per_platform
        limit = max(1, min(50, limit))

        queries = generate_queries(
            raw_query,
            youtube_limit=self.settings.youtube_max_queries_per_search,
            instagram_web_limit=self.settings.instagram_max_queries_per_search,
        )

        client = self._get_client()
        semaphore = asyncio.Semaphore(self.settings.max_concurrent_requests)

        (yt_resp, yt_cached), (ig_resp, ig_cached) = await asyncio.gather(
            self._run_youtube(client, queries, limit, semaphore, use_cache),
            self._run_instagram(client, queries, limit, semaphore, use_cache),
        )

        total_ms = round((time.perf_counter() - started) * 1000, 2)
        top_warnings: list[str] = []
        if yt_resp.status != PlatformStatus.SUCCESS and yt_resp.message:
            top_warnings.append(f"YouTube ({yt_resp.status.value}): {yt_resp.message}")
        if ig_resp.status != PlatformStatus.SUCCESS and ig_resp.message:
            top_warnings.append(f"Instagram ({ig_resp.status.value}): {ig_resp.message}")

        return SearchResponse(
            query=raw_query,
            normalized_query=queries.normalized_query,
            cached=yt_cached or ig_cached,
            execution_time_ms=total_ms,
            youtube=yt_resp,
            instagram=ig_resp,
            warnings=top_warnings,
        )
