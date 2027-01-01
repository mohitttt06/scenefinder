"""SceneFinder V2 intelligent orchestration: TMDB + Gemini + Budgeted 3-section retrieval."""

import asyncio
import copy
import time
from typing import Literal

import httpx

from app.config import Settings
from app.engine.character_discovery import CharacterDiscoveryService
from app.engine.character_relevance import (
    filter_character_instagram_results,
    filter_character_youtube_results,
    filter_duo_instagram_results,
    filter_duo_youtube_results,
)
from app.engine.deduplication import (
    deduplicate_instagram_results,
    deduplicate_youtube_results,
)
from app.engine.normalizer import normalize_user_query
from app.engine.query_generator import GeneratedQueries
from app.engine.ranking import rank_instagram_results, rank_youtube_results
from app.engine.relevance import filter_instagram_results, filter_youtube_results
from app.engine.request_budget import DailyQuotaTracker, RequestBudget
from app.engine.search_planner import (
    build_character_queries,
    build_duo_queries,
    build_general_queries_v2,
)
from app.engine.title_resolver import TitleResolver
from app.models import (
    InstagramPlatformResponse,
    InstagramResult,
    PlatformStatus,
    YouTubePlatformResponse,
    YouTubeResult,
)
from app.models_v2 import (
    CharacterGroupResult,
    CharacterPairProfile,
    CharacterProfile,
    DuoGroupResult,
    GroupSearchStatus,
    IntelligencePlan,
    TitleResolutionResult,
    TmdbMediaDetails,
    V2CharactersSection,
    V2DuosSection,
    V2ExpandGroupResponse,
    V2GeneralSection,
    V2SearchResponse,
    V2SectionSearchResponse,
)
from app.providers.instagram import InstagramProviderRouter, build_manual_search_aids
from app.providers.youtube import YouTubeProvider
from app.storage.cache import SQLiteSearchCache


def _media_cache_key(normalized_query: str, media: TmdbMediaDetails | None) -> str:
    if media is not None:
        return f"tmdb:{media.media_type}:{media.tmdb_id}"
    return f"kw:{normalized_query.casefold()}"


def _empty_yt_response(
    status: PlatformStatus,
    message: str | None = None,
) -> YouTubePlatformResponse:
    return YouTubePlatformResponse(
        status=status,
        provider="youtube_data_api_v3",
        message=message,
    )


def _empty_ig_response(
    provider: str,
    status: PlatformStatus,
    hashtags: list[str],
    message: str | None = None,
) -> InstagramPlatformResponse:
    return InstagramPlatformResponse(
        status=status,
        provider=provider,
        message=message,
        hashtags_used=hashtags,
        manual_search_aids=build_manual_search_aids(hashtags),
    )


def _derive_group_status(
    yt: YouTubePlatformResponse,
    ig: InstagramPlatformResponse,
) -> GroupSearchStatus:
    if yt.results or ig.results:
        limited_states = {
            PlatformStatus.PARTIAL_RESULTS,
            PlatformStatus.BUDGET_EXHAUSTED,
            PlatformStatus.RATE_LIMITED,
        }
        if yt.status in limited_states or ig.status in limited_states:
            return GroupSearchStatus.PARTIAL_RESULTS
        return GroupSearchStatus.RESULTS_FOUND
    if (
        yt.status == PlatformStatus.RATE_LIMITED
        and ig.status in (PlatformStatus.RATE_LIMITED, PlatformStatus.BUDGET_EXHAUSTED, PlatformStatus.MISSING_CREDENTIALS)
    ):
        return GroupSearchStatus.QUOTA_EXHAUSTED
    if (
        yt.status == PlatformStatus.BUDGET_EXHAUSTED
        and ig.status in (PlatformStatus.BUDGET_EXHAUSTED, PlatformStatus.NO_RESULTS, PlatformStatus.MISSING_CREDENTIALS)
    ):
        return GroupSearchStatus.BUDGET_EXHAUSTED
    if ig.status == PlatformStatus.BUDGET_EXHAUSTED and yt.status in (
        PlatformStatus.NO_RESULTS,
        PlatformStatus.MISSING_CREDENTIALS,
    ):
        return GroupSearchStatus.BUDGET_EXHAUSTED
    if yt.status in (
        PlatformStatus.NO_RESULTS,
        PlatformStatus.SUCCESS,
        PlatformStatus.PARTIAL_RESULTS,
    ) or ig.status in (
        PlatformStatus.NO_RESULTS,
        PlatformStatus.SUCCESS,
        PlatformStatus.PARTIAL_RESULTS,
    ):
        return GroupSearchStatus.NO_RELEVANT_RESULTS
    return GroupSearchStatus.PROVIDER_UNAVAILABLE


def _yt_settings_for(settings: Settings, max_queries: int, results_per_query: int) -> Settings:
    copied = copy.copy(settings)
    object.__setattr__(copied, "youtube_max_queries_per_search", max_queries)
    object.__setattr__(copied, "youtube_results_per_query", results_per_query)
    return copied


def _ig_settings_for(settings: Settings, max_queries: int, results_per_query: int) -> Settings:
    copied = copy.copy(settings)
    object.__setattr__(copied, "instagram_max_queries_per_search", max_queries)
    object.__setattr__(copied, "instagram_results_per_query", results_per_query)
    return copied


class SearchServiceV2:
    """Orchestrates V2 intelligence planning, progressive group retrieval, budgeting, and caching."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        cache: SQLiteSearchCache | None = None,
        daily_tracker: DailyQuotaTracker | None = None,
        title_resolver: TitleResolver | None = None,
        character_discovery: CharacterDiscoveryService | None = None,
    ) -> None:
        self.settings = settings
        self._external_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None
        self.cache = cache or (
            SQLiteSearchCache(settings.cache_db_resolved_path(), settings.cache_ttl_seconds)
            if settings.cache_enabled
            else None
        )
        self.daily_tracker = daily_tracker or DailyQuotaTracker(settings.cache_db_resolved_path())
        self.title_resolver = title_resolver or TitleResolver(settings)
        self.character_discovery = character_discovery or CharacterDiscoveryService(settings)

        # In-flight request coalescing registries (locks lazily bound to current running loop)
        self._inflight_plans: dict[str, asyncio.Task[tuple[TitleResolutionResult, IntelligencePlan]]] = {}
        self._inflight_searches: dict[str, asyncio.Task[V2SearchResponse]] = {}
        self._coalesce_lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    async def _run_adaptive_youtube(
        self,
        *,
        client: httpx.AsyncClient,
        base_queries: GeneratedQueries,
        reused_items: list[YouTubeResult],
        filter_fn,
        budget: RequestBudget,
        semaphore: asyncio.Semaphore,
        max_results: int,
        max_upstream_calls: int,
        ceiling_total: int | None,
        seen_queries: set[str] | None,
        query_lock: asyncio.Lock | None,
        results_per_query: int,
        adaptive_stop_threshold: int = 2,
        reuse_skip_threshold: int = 3,
    ) -> YouTubePlatformResponse:
        if len(reused_items) >= reuse_skip_threshold:
            ranked = rank_youtube_results(deduplicate_youtube_results(reused_items), max_results)
            return YouTubePlatformResponse(
                status=PlatformStatus.SUCCESS,
                message="Populated from cross-section result reuse (saved YouTube quota).",
                raw_count=len(reused_items),
                unique_count=len(ranked),
                filtered_count=len(ranked),
                results=ranked,
            )

        if not self.settings.youtube_configured:
            if reused_items:
                ranked = rank_youtube_results(deduplicate_youtube_results(reused_items), max_results)
                return YouTubePlatformResponse(
                    status=PlatformStatus.PARTIAL_RESULTS,
                    message="YOUTUBE_API_KEY not configured; showing reused matches only.",
                    results=ranked,
                    filtered_count=len(ranked),
                )
            return _empty_yt_response(PlatformStatus.MISSING_CREDENTIALS, "YOUTUBE_API_KEY not configured.")

        started = time.perf_counter()
        raw_pool: list[YouTubeResult] = list(reused_items)
        filtered = filter_fn(deduplicate_youtube_results(raw_pool)) if raw_pool else []
        executed_queries: list[str] = []
        warnings: list[str] = []
        raw_count = 0
        executed_calls = 0
        budget_stopped = False
        upstream_rate_limited = False
        last_err_status: PlatformStatus | None = None
        last_err_msg: str | None = None

        yt_provider = YouTubeProvider(_yt_settings_for(self.settings, 1, results_per_query))
        for q_str in base_queries.youtube_queries:
            if executed_calls >= max_upstream_calls:
                break
            if executed_calls >= 1 and len(filtered) >= adaptive_stop_threshold:
                break

            q_key = q_str.strip().casefold()
            if seen_queries is not None:
                if query_lock is not None:
                    async with query_lock:
                        if q_key in seen_queries:
                            continue
                        seen_queries.add(q_key)
                else:
                    if q_key in seen_queries:
                        continue
                    seen_queries.add(q_key)

            if not budget.reserve_youtube(1, max_total=ceiling_total):
                budget_stopped = True
                break

            single_q = GeneratedQueries(
                raw_query=base_queries.raw_query,
                normalized_query=base_queries.normalized_query,
                hashtag_slug=base_queries.hashtag_slug,
                youtube_queries=[q_str],
                instagram_hashtags=base_queries.instagram_hashtags,
                instagram_web_queries=[],
            )
            outcome = await yt_provider.search(client, single_q, semaphore)
            executed_queries.append(q_str)
            executed_calls += 1
            raw_count += outcome.raw_count
            warnings.extend(outcome.warnings)

            if outcome.status == PlatformStatus.RATE_LIMITED:
                budget.mark_upstream_youtube_exhausted()
                budget.refund_youtube(1)
                upstream_rate_limited = True
                last_err_status = PlatformStatus.RATE_LIMITED
                last_err_msg = outcome.message or "YouTube Data API v3 daily quota exceeded upstream."
                break
            if outcome.status in (
                PlatformStatus.PROVIDER_ERROR,
                PlatformStatus.TIMEOUT,
                PlatformStatus.ACCESS_RESTRICTED,
            ):
                last_err_status = outcome.status
                last_err_msg = outcome.message
                if outcome.items:
                    raw_pool.extend(outcome.items)
                    filtered = filter_fn(deduplicate_youtube_results(raw_pool))
                break

            if outcome.raw_count > 0:
                budget.record_youtube(0, 1)
            raw_pool.extend(outcome.items)
            merged = deduplicate_youtube_results(raw_pool)
            filtered = filter_fn(merged)

        merged_final = deduplicate_youtube_results(raw_pool)
        ranked = rank_youtube_results(filtered, max_results)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

        msg: str | None = None
        if ranked:
            if upstream_rate_limited or (budget.upstream_youtube_exhausted and executed_calls == 0):
                status = PlatformStatus.PARTIAL_RESULTS
                msg = last_err_msg or "Partial YouTube results returned before upstream quota limit."
                warnings.append(msg)
            elif budget_stopped and executed_calls == 0:
                status = PlatformStatus.PARTIAL_RESULTS
                msg = budget.youtube_exhaustion_message(section_cap_reached=(ceiling_total is not None))
                warnings.append(msg)
            else:
                status = PlatformStatus.SUCCESS
        else:
            if upstream_rate_limited or budget.upstream_youtube_exhausted:
                status = PlatformStatus.RATE_LIMITED
                msg = last_err_msg or "YouTube Data API v3 daily project quota exceeded upstream."
            elif budget_stopped:
                status = PlatformStatus.BUDGET_EXHAUSTED
                msg = budget.youtube_exhaustion_message(section_cap_reached=(ceiling_total is not None))
            elif last_err_status is not None:
                status = last_err_status
                msg = last_err_msg
            else:
                status = PlatformStatus.NO_RESULTS
                msg = "No relevant YouTube scenepacks found for these queries."

        return YouTubePlatformResponse(
            status=status,
            provider=yt_provider.provider_name,
            message=msg,
            raw_count=raw_count,
            unique_count=len(merged_final),
            filtered_count=len(filtered),
            execution_time_ms=elapsed_ms,
            queries_executed=executed_queries,
            warnings=list(dict.fromkeys(warnings)),
            results=ranked,
        )

    async def _run_adaptive_instagram(
        self,
        *,
        client: httpx.AsyncClient,
        base_queries: GeneratedQueries,
        reused_items: list[InstagramResult],
        filter_fn,
        budget: RequestBudget,
        semaphore: asyncio.Semaphore,
        max_results: int,
        max_upstream_calls: int,
        ceiling_total: int | None,
        seen_queries: set[str] | None,
        query_lock: asyncio.Lock | None,
        results_per_query: int,
        adaptive_stop_threshold: int = 2,
        reuse_skip_threshold: int = 3,
    ) -> InstagramPlatformResponse:
        ig_provider_name = self.settings.resolve_instagram_provider_name()
        if len(reused_items) >= reuse_skip_threshold:
            ranked = rank_instagram_results(deduplicate_instagram_results(reused_items), max_results)
            return InstagramPlatformResponse(
                status=PlatformStatus.SUCCESS,
                provider=ig_provider_name,
                message="Populated from cross-section result reuse (saved Serper quota).",
                raw_count=len(reused_items),
                unique_count=len(ranked),
                filtered_count=len(ranked),
                hashtags_used=base_queries.instagram_hashtags,
                results=ranked,
                manual_search_aids=build_manual_search_aids(base_queries.instagram_hashtags),
            )

        if ig_provider_name == "unconfigured":
            return _empty_ig_response(
                "unconfigured",
                PlatformStatus.MISSING_CREDENTIALS,
                base_queries.instagram_hashtags,
                "No Instagram provider configured.",
            )

        started = time.perf_counter()
        raw_pool: list[InstagramResult] = list(reused_items)
        filtered = filter_fn(deduplicate_instagram_results(raw_pool)) if raw_pool else []
        executed_queries: list[str] = []
        warnings: list[str] = []
        raw_count = 0
        executed_calls = 0
        budget_stopped = False
        upstream_rate_limited = False
        last_err_status: PlatformStatus | None = None
        last_err_msg: str | None = None
        active_provider = ig_provider_name

        ig_router = InstagramProviderRouter(_ig_settings_for(self.settings, 1, results_per_query))
        for q_str in base_queries.instagram_web_queries:
            if executed_calls >= max_upstream_calls:
                break
            if executed_calls >= 1 and len(filtered) >= adaptive_stop_threshold:
                break

            q_key = q_str.strip().casefold()
            if seen_queries is not None:
                if query_lock is not None:
                    async with query_lock:
                        if q_key in seen_queries:
                            continue
                        seen_queries.add(q_key)
                else:
                    if q_key in seen_queries:
                        continue
                    seen_queries.add(q_key)

            if ig_provider_name == "serper" and not budget.reserve_serper(1, max_total=ceiling_total):
                budget_stopped = True
                break

            single_q = GeneratedQueries(
                raw_query=base_queries.raw_query,
                normalized_query=base_queries.normalized_query,
                hashtag_slug=base_queries.hashtag_slug,
                youtube_queries=[],
                instagram_hashtags=base_queries.instagram_hashtags,
                instagram_web_queries=[q_str],
            )
            outcome = await ig_router.search(client, single_q, semaphore)
            active_provider = outcome.provider
            executed_queries.append(q_str)
            executed_calls += 1
            raw_count += outcome.raw_count
            warnings.extend(outcome.warnings)

            if outcome.status == PlatformStatus.RATE_LIMITED:
                if ig_provider_name == "serper":
                    budget.mark_upstream_serper_exhausted()
                    budget.refund_serper(1)
                upstream_rate_limited = True
                last_err_status = PlatformStatus.RATE_LIMITED
                last_err_msg = outcome.message or "Instagram discovery upstream rate limit exceeded."
                break
            if outcome.status in (
                PlatformStatus.PROVIDER_ERROR,
                PlatformStatus.TIMEOUT,
                PlatformStatus.ACCESS_RESTRICTED,
            ):
                last_err_status = outcome.status
                last_err_msg = outcome.message
                if outcome.items:
                    raw_pool.extend(outcome.items)
                    filtered = filter_fn(deduplicate_instagram_results(raw_pool))
                break

            raw_pool.extend(outcome.items)
            merged = deduplicate_instagram_results(raw_pool)
            filtered = filter_fn(merged)

        merged_final = deduplicate_instagram_results(raw_pool)
        ranked = rank_instagram_results(filtered, max_results)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

        msg: str | None = None
        if ranked:
            if upstream_rate_limited or (budget.upstream_serper_exhausted and executed_calls == 0):
                status = PlatformStatus.PARTIAL_RESULTS
                msg = last_err_msg or "Partial Instagram results returned before upstream rate limit."
                warnings.append(msg)
            elif budget_stopped and executed_calls == 0:
                status = PlatformStatus.PARTIAL_RESULTS
                msg = budget.serper_exhaustion_message(section_cap_reached=(ceiling_total is not None))
                warnings.append(msg)
            else:
                status = PlatformStatus.SUCCESS
        else:
            if upstream_rate_limited or budget.upstream_serper_exhausted:
                status = PlatformStatus.RATE_LIMITED
                msg = last_err_msg or "Instagram discovery upstream rate limit exceeded."
            elif budget_stopped:
                status = PlatformStatus.BUDGET_EXHAUSTED
                msg = budget.serper_exhaustion_message(section_cap_reached=(ceiling_total is not None))
            elif last_err_status is not None:
                status = last_err_status
                msg = last_err_msg
            else:
                status = PlatformStatus.NO_RESULTS
                msg = "No relevant Instagram posts or reels matched."

        return InstagramPlatformResponse(
            status=status,
            provider=active_provider,
            message=msg,
            raw_count=raw_count,
            unique_count=len(merged_final),
            filtered_count=len(filtered),
            execution_time_ms=elapsed_ms,
            queries_executed=executed_queries,
            hashtags_used=base_queries.instagram_hashtags,
            warnings=list(dict.fromkeys(warnings)),
            results=ranked,
            manual_search_aids=build_manual_search_aids(base_queries.instagram_hashtags),
        )

    def _get_coalesce_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._coalesce_lock is None or self._lock_loop is not loop:
            self._coalesce_lock = asyncio.Lock()
            self._lock_loop = loop
            self._inflight_plans.clear()
            self._inflight_searches.clear()
        return self._coalesce_lock

    def _get_client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        loop = asyncio.get_running_loop()
        if (
            self._owned_client is None
            or self._owned_client.is_closed
            or self._client_loop is None
            or self._client_loop.is_closed()
            or self._client_loop is not loop
        ):
            limits = httpx.Limits(
                max_connections=max(12, self.settings.max_concurrent_requests * 3),
                max_keepalive_connections=max(6, self.settings.max_concurrent_requests),
            )
            timeout = httpx.Timeout(self.settings.http_timeout_seconds)
            self._owned_client = httpx.AsyncClient(
                timeout=timeout,
                limits=limits,
                follow_redirects=False,
                headers={"User-Agent": "SceneFinder/2.0 (+local-discovery-engine)"},
            )
            self._client_loop = loop
        return self._owned_client

    async def __aenter__(self) -> "SearchServiceV2":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owned_client is not None and not self._owned_client.is_closed:
            try:
                current_loop = asyncio.get_running_loop()
                if (
                    self._client_loop is None
                    or (not self._client_loop.is_closed() and self._client_loop is current_loop)
                ):
                    await self._owned_client.aclose()
            except RuntimeError:
                pass
            finally:
                self._owned_client = None
                self._client_loop = None
        close_discovery = getattr(self.character_discovery, "close", None)
        if callable(close_discovery):
            close_discovery()

    async def resolve_and_plan(
        self,
        raw_query: str,
        *,
        tmdb_id: int | None = None,
        media_type: Literal["movie", "tv"] | None = None,
        use_cache: bool = True,
        budget: RequestBudget | None = None,
    ) -> tuple[TitleResolutionResult, IntelligencePlan]:
        """Resolve TMDB title and generate validated Gemini character & duo plan with caching & coalescing."""
        normalized = normalize_user_query(raw_query)
        coalesce_key = (
            f"{normalized.casefold()}:{tmdb_id or ''}:{media_type or ''}:{int(use_cache)}"
        )

        created_task = False
        async with self._get_coalesce_lock():
            task = self._inflight_plans.get(coalesce_key)
            if task is None:
                task = asyncio.create_task(
                    self._resolve_and_plan_impl(
                        normalized,
                        tmdb_id=tmdb_id,
                        media_type=media_type,
                        use_cache=use_cache,
                    )
                )
                self._inflight_plans[coalesce_key] = task
                created_task = True

        try:
            resolution, plan = await task
        finally:
            if created_task:
                async with self._get_coalesce_lock():
                    self._inflight_plans.pop(coalesce_key, None)

        if budget is not None:
            budget.record_tmdb(resolution.tmdb_requests if not resolution.cached else 0)
            budget.record_gemini(plan.gemini_requests if not plan.analysis_cached else 0)
        return resolution, plan

    async def _resolve_and_plan_impl(
        self,
        normalized_query: str,
        *,
        tmdb_id: int | None,
        media_type: Literal["movie", "tv"] | None,
        use_cache: bool,
    ) -> tuple[TitleResolutionResult, IntelligencePlan]:
        client = self._get_client()
        tmdb_key = (
            SQLiteSearchCache.make_tmdb_key(f"id:{media_type}:{tmdb_id}")
            if (tmdb_id is not None and media_type is not None)
            else SQLiteSearchCache.make_tmdb_key(normalized_query)
        )

        resolution: TitleResolutionResult | None = None
        if use_cache and self.cache is not None:
            cached_res = self.cache.get(tmdb_key)
            if cached_res is not None:
                resolution = TitleResolutionResult.model_validate(cached_res).model_copy(
                    update={"cached": True, "tmdb_requests": 0}
                )

        if resolution is None:
            resolution = await self.title_resolver.resolve(
                client,
                normalized_query,
                tmdb_id=tmdb_id,
                media_type=media_type,
            )
            if (
                use_cache
                and self.cache is not None
                and resolution.status in ("resolved", "ambiguous", "not_found")
            ):
                self.cache.set_raw(
                    tmdb_key,
                    "tmdb_resolve",
                    resolution.model_dump(),
                    ttl_seconds=self.settings.analysis_cache_ttl_seconds,
                )

        media = resolution.resolved_media
        if media is None:
            plan = await self.character_discovery.build_plan(None)
            return resolution, plan

        analysis_key = SQLiteSearchCache.make_analysis_key(
            media.tmdb_id,
            media.media_type,
            self.settings.gemini_model,
        )
        if use_cache and self.cache is not None:
            cached_plan = self.cache.get(analysis_key)
            if cached_plan is not None:
                plan = IntelligencePlan.model_validate(cached_plan).model_copy(
                    update={"analysis_cached": True, "gemini_requests": 0}
                )
                return resolution, plan

        plan = await self.character_discovery.build_plan(media)
        if (
            use_cache
            and self.cache is not None
            and plan.analysis_source == "tmdb_gemini"
            and plan.gemini_status == PlatformStatus.SUCCESS.value
        ):
            self.cache.set_raw(
                analysis_key,
                "gemini_analysis",
                plan.model_dump(),
                ttl_seconds=self.settings.analysis_cache_ttl_seconds,
            )
        return resolution, plan

    async def _run_general_section(
        self,
        normalized_query: str,
        media: TmdbMediaDetails | None,
        *,
        series_abbreviations: list[str] | None = None,
        max_results: int,
        use_cache: bool,
        reuse_v1_cache: bool = False,
        budget: RequestBudget,
        semaphore: asyncio.Semaphore,
        seen_yt_queries: set[str] | None = None,
        seen_ig_queries: set[str] | None = None,
        query_lock: asyncio.Lock | None = None,
    ) -> V2GeneralSection:
        started = time.perf_counter()
        media_key = _media_cache_key(normalized_query, media)
        ig_provider_name = self.settings.resolve_instagram_provider_name()
        queries = build_general_queries_v2(
            normalized_query,
            media,
            series_abbreviations=series_abbreviations,
            youtube_limit=self.settings.youtube_max_queries_per_search,
            instagram_web_limit=self.settings.instagram_max_queries_per_search,
        )

        yt_cache_key = SQLiteSearchCache.make_context_key(
            "general", media_key, "all", "youtube", "youtube_data_api_v3", max_results
        )
        ig_cache_key = SQLiteSearchCache.make_context_key(
            "general", media_key, "all", "instagram", ig_provider_name, max_results
        )

        yt_resp: YouTubePlatformResponse | None = None
        ig_resp: InstagramPlatformResponse | None = None
        yt_cached = False
        ig_cached = False

        if use_cache and self.cache is not None:
            c_yt = self.cache.get(yt_cache_key)
            if c_yt is None and reuse_v1_cache:
                c_yt = self.cache.get(
                    SQLiteSearchCache.make_key(
                        "youtube", normalized_query, max_results, "youtube_data_api_v3"
                    )
                )
            if c_yt is not None:
                yt_resp = YouTubePlatformResponse.model_validate(c_yt)
                yt_cached = True
            if ig_provider_name != "unconfigured":
                c_ig = self.cache.get(ig_cache_key)
                if c_ig is None and reuse_v1_cache:
                    c_ig = self.cache.get(
                        SQLiteSearchCache.make_key(
                            "instagram", normalized_query, max_results, ig_provider_name
                        )
                    )
                if c_ig is not None:
                    ig_resp = InstagramPlatformResponse.model_validate(c_ig)
                    ig_cached = True

        client = self._get_client()

        async def _fetch_yt() -> YouTubePlatformResponse:
            if yt_resp is not None:
                return yt_resp
            resp = await self._run_adaptive_youtube(
                client=client,
                base_queries=queries,
                reused_items=[],
                filter_fn=lambda items: filter_youtube_results(items, normalized_query),
                budget=budget,
                semaphore=semaphore,
                max_results=max_results,
                max_upstream_calls=self.settings.youtube_max_queries_per_search,
                ceiling_total=None,
                seen_queries=seen_yt_queries,
                query_lock=query_lock,
                results_per_query=self.settings.youtube_results_per_query,
                adaptive_stop_threshold=5,
                reuse_skip_threshold=999,
            )
            if use_cache and self.cache is not None:
                self.cache.set(yt_cache_key, "youtube", resp.status, resp.model_dump())
            return resp

        async def _fetch_ig() -> InstagramPlatformResponse:
            if ig_resp is not None:
                return ig_resp
            resp = await self._run_adaptive_instagram(
                client=client,
                base_queries=queries,
                reused_items=[],
                filter_fn=lambda items: filter_instagram_results(items, normalized_query),
                budget=budget,
                semaphore=semaphore,
                max_results=max_results,
                max_upstream_calls=self.settings.instagram_max_queries_per_search,
                ceiling_total=None,
                seen_queries=seen_ig_queries,
                query_lock=query_lock,
                results_per_query=self.settings.instagram_results_per_query,
                adaptive_stop_threshold=5,
                reuse_skip_threshold=999,
            )
            if use_cache and self.cache is not None and ig_provider_name != "unconfigured":
                self.cache.set(ig_cache_key, "instagram", resp.status, resp.model_dump())
            return resp

        final_yt, final_ig = await asyncio.gather(_fetch_yt(), _fetch_ig())
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        overall_status = (
            PlatformStatus.SUCCESS
            if (final_yt.results or final_ig.results)
            else final_yt.status
        )
        return V2GeneralSection(
            status=overall_status,
            cached=yt_cached or ig_cached,
            execution_time_ms=elapsed_ms,
            youtube=final_yt,
            instagram=final_ig,
        )

    async def _search_single_character(
        self,
        character: CharacterProfile,
        media: TmdbMediaDetails | None,
        normalized_query: str,
        general_yt: list[YouTubeResult],
        general_ig: list[InstagramResult],
        *,
        series_abbreviations: list[str] | None = None,
        max_results: int,
        use_cache: bool,
        budget: RequestBudget,
        semaphore: asyncio.Semaphore,
        allow_upstream: bool,
        max_upstream_calls: int = 1,
        ceiling_yt: int | None = None,
        ceiling_serp: int | None = None,
        seen_yt_queries: set[str] | None = None,
        seen_ig_queries: set[str] | None = None,
        query_lock: asyncio.Lock | None = None,
    ) -> CharacterGroupResult:
        started = time.perf_counter()
        media_key = _media_cache_key(normalized_query, media)
        ig_provider_name = self.settings.resolve_instagram_provider_name()
        queries = build_character_queries(
            character,
            media,
            normalized_query,
            series_abbreviations=series_abbreviations,
            youtube_limit=max(2, max_upstream_calls),
            instagram_web_limit=max(2, max_upstream_calls),
        )

        # 1. Reuse already discovered General results before spending quota
        reused_yt = filter_character_youtube_results(
            general_yt, character, media, normalized_query, series_abbreviations
        )
        reused_ig = filter_character_instagram_results(
            general_ig, character, media, normalized_query, series_abbreviations
        )

        yt_cache_key = SQLiteSearchCache.make_context_key(
            "char", media_key, character.character_id, "youtube", "youtube_data_api_v3", max_results
        )
        ig_cache_key = SQLiteSearchCache.make_context_key(
            "char", media_key, character.character_id, "instagram", ig_provider_name, max_results
        )

        cached_yt_data = self.cache.get(yt_cache_key) if (use_cache and self.cache) else None
        cached_ig_data = (
            self.cache.get(ig_cache_key)
            if (use_cache and self.cache and ig_provider_name != "unconfigured")
            else None
        )

        if not allow_upstream and cached_yt_data is None and cached_ig_data is None:
            ranked_yt = rank_youtube_results(deduplicate_youtube_results(reused_yt), max_results)
            ranked_ig = rank_instagram_results(deduplicate_instagram_results(reused_ig), max_results)
            yt_resp = _empty_yt_response(
                PlatformStatus.SUCCESS if ranked_yt else PlatformStatus.NO_RESULTS,
                None if ranked_yt else "Pending upstream search (deferred to conserve quota).",
            ).model_copy(update={"results": ranked_yt, "filtered_count": len(ranked_yt)})
            ig_resp = _empty_ig_response(
                ig_provider_name,
                PlatformStatus.SUCCESS if ranked_ig else PlatformStatus.NO_RESULTS,
                queries.instagram_hashtags,
                None if ranked_ig else "Pending upstream search (deferred to conserve quota).",
            ).model_copy(update={"results": ranked_ig, "filtered_count": len(ranked_ig)})
            return CharacterGroupResult(
                character=character,
                group_status=GroupSearchStatus.PENDING,
                message="Not yet searched upstream (click Search character to fetch additional links).",
                execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
                youtube=yt_resp,
                instagram=ig_resp,
            )

        client = self._get_client()
        yt_used_cache = False
        ig_used_cache = False

        async def _run_yt() -> YouTubePlatformResponse:
            nonlocal yt_used_cache
            if cached_yt_data is not None:
                yt_used_cache = True
                return YouTubePlatformResponse.model_validate(cached_yt_data)
            resp = await self._run_adaptive_youtube(
                client=client,
                base_queries=queries,
                reused_items=reused_yt,
                filter_fn=lambda items: filter_character_youtube_results(
                    items, character, media, normalized_query, series_abbreviations
                ),
                budget=budget,
                semaphore=semaphore,
                max_results=max_results,
                max_upstream_calls=max_upstream_calls,
                ceiling_total=ceiling_yt,
                seen_queries=seen_yt_queries,
                query_lock=query_lock,
                results_per_query=10,
                adaptive_stop_threshold=2,
                reuse_skip_threshold=3,
            )
            if use_cache and self.cache is not None:
                self.cache.set(yt_cache_key, "youtube", resp.status, resp.model_dump())
            return resp

        async def _run_ig() -> InstagramPlatformResponse:
            nonlocal ig_used_cache
            if cached_ig_data is not None:
                ig_used_cache = True
                return InstagramPlatformResponse.model_validate(cached_ig_data)
            resp = await self._run_adaptive_instagram(
                client=client,
                base_queries=queries,
                reused_items=reused_ig,
                filter_fn=lambda items: filter_character_instagram_results(
                    items, character, media, normalized_query, series_abbreviations
                ),
                budget=budget,
                semaphore=semaphore,
                max_results=max_results,
                max_upstream_calls=max_upstream_calls,
                ceiling_total=ceiling_serp,
                seen_queries=seen_ig_queries,
                query_lock=query_lock,
                results_per_query=8,
                adaptive_stop_threshold=2,
                reuse_skip_threshold=3,
            )
            if use_cache and self.cache is not None and ig_provider_name != "unconfigured":
                self.cache.set(ig_cache_key, "instagram", resp.status, resp.model_dump())
            return resp

        yt_res, ig_res = await asyncio.gather(_run_yt(), _run_ig())
        g_status = _derive_group_status(yt_res, ig_res)
        g_msg: str | None = None
        if g_status == GroupSearchStatus.PARTIAL_RESULTS:
            g_msg = "Partial results shown (some upstream queries deferred due to budget or rate limit)."
        elif g_status == GroupSearchStatus.BUDGET_EXHAUSTED:
            g_msg = yt_res.message or ig_res.message or "Internal search budget exhausted."
        elif g_status == GroupSearchStatus.QUOTA_EXHAUSTED:
            g_msg = yt_res.message or ig_res.message or "Upstream provider quota exhausted."
        elif g_status != GroupSearchStatus.RESULTS_FOUND:
            g_msg = "No matching scenepacks found for this character."
        return CharacterGroupResult(
            character=character,
            group_status=g_status,
            message=g_msg,
            cached=yt_used_cache or ig_used_cache,
            execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
            youtube=yt_res,
            instagram=ig_res,
        )

    async def _search_single_duo(
        self,
        pair: CharacterPairProfile,
        all_characters: list[CharacterProfile],
        media: TmdbMediaDetails | None,
        normalized_query: str,
        reuse_yt_pool: list[YouTubeResult],
        reuse_ig_pool: list[InstagramResult],
        *,
        series_abbreviations: list[str] | None = None,
        max_results: int,
        use_cache: bool,
        budget: RequestBudget,
        semaphore: asyncio.Semaphore,
        allow_upstream: bool,
        max_upstream_calls: int = 2,
        ceiling_yt: int | None = None,
        ceiling_serp: int | None = None,
        seen_yt_queries: set[str] | None = None,
        seen_ig_queries: set[str] | None = None,
        query_lock: asyncio.Lock | None = None,
    ) -> DuoGroupResult:
        started = time.perf_counter()
        media_key = _media_cache_key(normalized_query, media)
        ig_provider_name = self.settings.resolve_instagram_provider_name()
        queries = build_duo_queries(
            pair,
            media,
            normalized_query,
            all_characters=all_characters,
            series_abbreviations=series_abbreviations,
            youtube_limit=max(2, max_upstream_calls),
            instagram_web_limit=max(2, max_upstream_calls),
        )

        reused_yt = filter_duo_youtube_results(
            reuse_yt_pool, pair, all_characters, media, normalized_query, series_abbreviations
        )
        reused_ig = filter_duo_instagram_results(
            reuse_ig_pool, pair, all_characters, media, normalized_query, series_abbreviations
        )

        yt_cache_key = SQLiteSearchCache.make_context_key(
            "duo", media_key, pair.pair_id, "youtube", "youtube_data_api_v3", max_results
        )
        ig_cache_key = SQLiteSearchCache.make_context_key(
            "duo", media_key, pair.pair_id, "instagram", ig_provider_name, max_results
        )

        cached_yt_data = self.cache.get(yt_cache_key) if (use_cache and self.cache) else None
        cached_ig_data = (
            self.cache.get(ig_cache_key)
            if (use_cache and self.cache and ig_provider_name != "unconfigured")
            else None
        )

        if not allow_upstream and cached_yt_data is None and cached_ig_data is None:
            ranked_yt = rank_youtube_results(deduplicate_youtube_results(reused_yt), max_results)
            ranked_ig = rank_instagram_results(deduplicate_instagram_results(reused_ig), max_results)
            yt_resp = _empty_yt_response(
                PlatformStatus.SUCCESS if ranked_yt else PlatformStatus.NO_RESULTS,
                None if ranked_yt else "Pending upstream search (deferred to conserve quota).",
            ).model_copy(update={"results": ranked_yt, "filtered_count": len(ranked_yt)})
            ig_resp = _empty_ig_response(
                ig_provider_name,
                PlatformStatus.SUCCESS if ranked_ig else PlatformStatus.NO_RESULTS,
                queries.instagram_hashtags,
                None if ranked_ig else "Pending upstream search (deferred to conserve quota).",
            ).model_copy(update={"results": ranked_ig, "filtered_count": len(ranked_ig)})
            return DuoGroupResult(
                pair=pair,
                group_status=GroupSearchStatus.PENDING,
                message="Not yet searched upstream (click Search duo to fetch additional links).",
                execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
                youtube=yt_resp,
                instagram=ig_resp,
            )

        client = self._get_client()
        yt_used_cache = False
        ig_used_cache = False

        async def _run_yt() -> YouTubePlatformResponse:
            nonlocal yt_used_cache
            if cached_yt_data is not None:
                yt_used_cache = True
                return YouTubePlatformResponse.model_validate(cached_yt_data)
            resp = await self._run_adaptive_youtube(
                client=client,
                base_queries=queries,
                reused_items=reused_yt,
                filter_fn=lambda items: filter_duo_youtube_results(
                    items, pair, all_characters, media, normalized_query, series_abbreviations
                ),
                budget=budget,
                semaphore=semaphore,
                max_results=max_results,
                max_upstream_calls=max_upstream_calls,
                ceiling_total=ceiling_yt,
                seen_queries=seen_yt_queries,
                query_lock=query_lock,
                results_per_query=10,
                adaptive_stop_threshold=2,
                reuse_skip_threshold=3,
            )
            if use_cache and self.cache is not None:
                self.cache.set(yt_cache_key, "youtube", resp.status, resp.model_dump())
            return resp

        async def _run_ig() -> InstagramPlatformResponse:
            nonlocal ig_used_cache
            if cached_ig_data is not None:
                ig_used_cache = True
                return InstagramPlatformResponse.model_validate(cached_ig_data)
            resp = await self._run_adaptive_instagram(
                client=client,
                base_queries=queries,
                reused_items=reused_ig,
                filter_fn=lambda items: filter_duo_instagram_results(
                    items, pair, all_characters, media, normalized_query, series_abbreviations
                ),
                budget=budget,
                semaphore=semaphore,
                max_results=max_results,
                max_upstream_calls=max_upstream_calls,
                ceiling_total=ceiling_serp,
                seen_queries=seen_ig_queries,
                query_lock=query_lock,
                results_per_query=8,
                adaptive_stop_threshold=2,
                reuse_skip_threshold=3,
            )
            if use_cache and self.cache is not None and ig_provider_name != "unconfigured":
                self.cache.set(ig_cache_key, "instagram", resp.status, resp.model_dump())
            return resp

        yt_res, ig_res = await asyncio.gather(_run_yt(), _run_ig())
        g_status = _derive_group_status(yt_res, ig_res)
        g_msg: str | None = None
        if g_status == GroupSearchStatus.PARTIAL_RESULTS:
            g_msg = "Partial results shown (some upstream queries deferred due to budget or rate limit)."
        elif g_status == GroupSearchStatus.BUDGET_EXHAUSTED:
            g_msg = yt_res.message or ig_res.message or "Internal search budget exhausted."
        elif g_status == GroupSearchStatus.QUOTA_EXHAUSTED:
            g_msg = yt_res.message or ig_res.message or "Upstream provider quota exhausted."
        elif g_status != GroupSearchStatus.RESULTS_FOUND:
            g_msg = "No matching scenepacks found for this character duo."
        return DuoGroupResult(
            pair=pair,
            group_status=g_status,
            message=g_msg,
            cached=yt_used_cache or ig_used_cache,
            execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
            youtube=yt_res,
            instagram=ig_res,
        )

    async def search(
        self,
        raw_query: str,
        *,
        tmdb_id: int | None = None,
        media_type: Literal["movie", "tv"] | None = None,
        max_results: int | None = None,
        use_cache: bool = True,
        auto_characters: int | None = None,
        auto_pairs: int | None = None,
        reuse_general_cache: bool = False,
    ) -> V2SearchResponse:
        """Execute full V2 three-section search with coalescing and request budgeting."""
        normalized = normalize_user_query(raw_query)
        limit = max(1, min(20, max_results or self.settings.v2_group_max_results))
        char_limit = (
            auto_characters
            if auto_characters is not None
            else self.settings.v2_auto_search_characters
        )
        pair_limit = (
            auto_pairs if auto_pairs is not None else self.settings.v2_auto_search_pairs
        )

        coalesce_key = (
            f"{normalized.casefold()}:{tmdb_id or ''}:{media_type or ''}:"
            f"{limit}:{int(use_cache)}:{char_limit}:{pair_limit}:{int(reuse_general_cache)}"
        )

        created_task = False
        async with self._get_coalesce_lock():
            task = self._inflight_searches.get(coalesce_key)
            if task is None:
                task = asyncio.create_task(
                    self._search_impl(
                        raw_query,
                        normalized,
                        tmdb_id=tmdb_id,
                        media_type=media_type,
                        limit=limit,
                        use_cache=use_cache,
                        char_limit=char_limit,
                        pair_limit=pair_limit,
                        reuse_general_cache=reuse_general_cache,
                    )
                )
                self._inflight_searches[coalesce_key] = task
                created_task = True

        try:
            return await task
        finally:
            if created_task:
                async with self._get_coalesce_lock():
                    self._inflight_searches.pop(coalesce_key, None)

    async def _search_impl(
        self,
        raw_query: str,
        normalized_query: str,
        *,
        tmdb_id: int | None,
        media_type: Literal["movie", "tv"] | None,
        limit: int,
        use_cache: bool,
        char_limit: int,
        pair_limit: int,
        reuse_general_cache: bool = False,
    ) -> V2SearchResponse:
        started = time.perf_counter()
        budget = RequestBudget(self.settings, self.daily_tracker)
        semaphore = asyncio.Semaphore(self.settings.max_concurrent_requests)
        seen_yt_queries: set[str] = set()
        seen_ig_queries: set[str] = set()
        query_lock = asyncio.Lock()

        # Start General search immediately alongside TMDB + Gemini intelligence!
        # Wait: if user supplied explicit tmdb_id, resolve first so alternative_titles & abbreviations enrich general;
        # otherwise run General immediately in parallel with TMDB + Gemini so General isn't delayed!
        if tmdb_id is not None and media_type is not None:
            resolution, plan = await self.resolve_and_plan(
                normalized_query,
                tmdb_id=tmdb_id,
                media_type=media_type,
                use_cache=use_cache,
                budget=budget,
            )
            general_section = await self._run_general_section(
                normalized_query,
                resolution.resolved_media,
                series_abbreviations=plan.series_abbreviations,
                max_results=self.settings.default_max_results_per_platform,
                use_cache=use_cache,
                reuse_v1_cache=reuse_general_cache,
                budget=budget,
                semaphore=semaphore,
                seen_yt_queries=seen_yt_queries,
                seen_ig_queries=seen_ig_queries,
                query_lock=query_lock,
            )
        else:
            (resolution, plan), general_section = await asyncio.gather(
                self.resolve_and_plan(
                    normalized_query,
                    use_cache=use_cache,
                    budget=budget,
                ),
                self._run_general_section(
                    normalized_query,
                    None,
                    max_results=self.settings.default_max_results_per_platform,
                    use_cache=use_cache,
                    reuse_v1_cache=True,
                    budget=budget,
                    semaphore=semaphore,
                    seen_yt_queries=seen_yt_queries,
                    seen_ig_queries=seen_ig_queries,
                    query_lock=query_lock,
                ),
            )

        media = resolution.resolved_media
        abbrevs = plan.series_abbreviations

        # Reserve guaranteed quota for active Duo groups BEFORE Characters spend the pool.
        # Unused General and Character calls remain in `budget` and are redistributed to Duos!
        auto_duos = min(pair_limit, len(plan.pairs))
        rem_yt = budget.remaining_youtube()
        rem_serp = budget.remaining_serper()
        duo_yt_holdback = min(auto_duos, max(1, rem_yt // 2)) if (auto_duos > 0 and rem_yt > 0) else 0
        duo_serp_holdback = (
            min(auto_duos, max(1, rem_serp // 2)) if (auto_duos > 0 and rem_serp > 0) else 0
        )
        char_yt_ceiling = budget.youtube_search_requests + max(0, rem_yt - duo_yt_holdback)
        char_serp_ceiling = budget.serper_requests + max(0, rem_serp - duo_serp_holdback)

        char_started = time.perf_counter()
        char_tasks = [
            self._search_single_character(
                char,
                media,
                normalized_query,
                general_section.youtube.results,
                general_section.instagram.results,
                series_abbreviations=abbrevs,
                max_results=limit,
                use_cache=use_cache,
                budget=budget,
                semaphore=semaphore,
                allow_upstream=(idx < char_limit),
                max_upstream_calls=1,
                ceiling_yt=char_yt_ceiling,
                ceiling_serp=char_serp_ceiling,
                seen_yt_queries=seen_yt_queries,
                seen_ig_queries=seen_ig_queries,
                query_lock=query_lock,
            )
            for idx, char in enumerate(plan.characters)
        ]
        char_groups = list(await asyncio.gather(*char_tasks)) if char_tasks else []
        groups_ms = round((time.perf_counter() - char_started) * 1000, 2)

        # Pool General + searched Character results so any duo-matching items are reused at zero API cost
        duo_reuse_yt = deduplicate_youtube_results(
            [
                *general_section.youtube.results,
                *(r for g in char_groups for r in g.youtube.results),
            ]
        )
        duo_reuse_ig = deduplicate_instagram_results(
            [
                *general_section.instagram.results,
                *(r for g in char_groups for r in g.instagram.results),
            ]
        )

        duo_started = time.perf_counter()
        duo_tasks = [
            self._search_single_duo(
                pair,
                plan.characters,
                media,
                normalized_query,
                duo_reuse_yt,
                duo_reuse_ig,
                series_abbreviations=abbrevs,
                max_results=limit,
                use_cache=use_cache,
                budget=budget,
                semaphore=semaphore,
                allow_upstream=(idx < pair_limit),
                max_upstream_calls=2,
                ceiling_yt=None,
                ceiling_serp=None,
                seen_yt_queries=seen_yt_queries,
                seen_ig_queries=seen_ig_queries,
                query_lock=query_lock,
            )
            for idx, pair in enumerate(plan.pairs)
        ]
        duo_groups = list(await asyncio.gather(*duo_tasks)) if duo_tasks else []

        char_searched = sum(1 for g in char_groups if g.group_status != GroupSearchStatus.PENDING)
        char_pending = sum(1 for g in char_groups if g.group_status == GroupSearchStatus.PENDING)
        duo_searched = sum(1 for g in duo_groups if g.group_status != GroupSearchStatus.PENDING)
        duo_pending = sum(1 for g in duo_groups if g.group_status == GroupSearchStatus.PENDING)

        chars_section = V2CharactersSection(
            status=(
                "available"
                if char_groups
                else ("unavailable" if resolution.status != "not_found" else "not_applicable")
            ),
            total_discovered=len(char_groups),
            searched_count=char_searched,
            pending_count=char_pending,
            execution_time_ms=groups_ms,
            groups=list(char_groups),
            warnings=list(plan.warnings),
        )
        duos_section = V2DuosSection(
            status=(
                "available"
                if duo_groups
                else ("unavailable" if plan.analysis_source != "tmdb_gemini" else "no_pairs")
            ),
            total_discovered=len(duo_groups),
            searched_count=duo_searched,
            pending_count=duo_pending,
            execution_time_ms=round((time.perf_counter() - duo_started) * 1000, 2),
            groups=list(duo_groups),
            warnings=(
                ["Intelligent duo recommendations unavailable; Gemini analysis did not succeed."]
                if (media is not None and not duo_groups and plan.analysis_source != "tmdb_gemini")
                else []
            ),
        )

        top_warnings: list[str] = []
        if resolution.message:
            top_warnings.append(resolution.message)
        top_warnings.extend(plan.warnings)

        return V2SearchResponse(
            query=raw_query,
            normalized_query=normalized_query,
            execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
            title_resolution=resolution,
            intelligence=plan,
            general=general_section,
            characters=chars_section,
            duos=duos_section,
            budget=budget.to_summary(),
            warnings=list(dict.fromkeys(top_warnings)),
        )

    async def expand_group(
        self,
        raw_query: str,
        *,
        kind: Literal["character", "duo"],
        target_id: str,
        tmdb_id: int | None = None,
        media_type: Literal["movie", "tv"] | None = None,
        max_results: int | None = None,
        use_cache: bool = True,
    ) -> V2ExpandGroupResponse:
        """On-demand retrieval for a single pending character or duo group."""
        normalized = normalize_user_query(raw_query)
        limit = max(1, min(20, max_results or self.settings.v2_group_max_results))
        budget = RequestBudget(self.settings, self.daily_tracker, youtube_limit=2, serper_limit=2)
        semaphore = asyncio.Semaphore(self.settings.max_concurrent_requests)

        resolution, plan = await self.resolve_and_plan(
            normalized,
            tmdb_id=tmdb_id,
            media_type=media_type,
            use_cache=use_cache,
            budget=budget,
        )
        media = resolution.resolved_media
        media_key = _media_cache_key(normalized, media)

        # Reuse cached general (and character for duo) hits if available (0 extra quota)
        general_yt, general_ig = self._load_cached_pools(
            normalized,
            media_key,
            plan.characters,
            group_limit=limit,
            include_characters=(kind == "duo"),
        )

        if kind == "character":
            char = next((c for c in plan.characters if c.character_id == target_id), None)
            if char is None:
                raise ValueError(f"Character '{target_id}' was not found in resolved plan.")
            group = await self._search_single_character(
                char,
                media,
                normalized,
                general_yt,
                general_ig,
                series_abbreviations=plan.series_abbreviations,
                max_results=limit,
                use_cache=use_cache,
                budget=budget,
                semaphore=semaphore,
                allow_upstream=True,
                max_upstream_calls=2,
            )
            return V2ExpandGroupResponse(
                kind="character",
                media_key=media_key,
                group=group,
                budget=budget.to_summary(),
            )

        pair = next((p for p in plan.pairs if p.pair_id == target_id), None)
        if pair is None:
            raise ValueError(f"Duo pair '{target_id}' was not found in resolved plan.")
        group_duo = await self._search_single_duo(
            pair,
            plan.characters,
            media,
            normalized,
            general_yt,
            general_ig,
            series_abbreviations=plan.series_abbreviations,
            max_results=limit,
            use_cache=use_cache,
            budget=budget,
            semaphore=semaphore,
            allow_upstream=True,
            max_upstream_calls=2,
        )
        return V2ExpandGroupResponse(
            kind="duo",
            media_key=media_key,
            group=group_duo,
            budget=budget.to_summary(),
        )

    def _load_cached_pools(
        self,
        normalized: str,
        media_key: str,
        characters: list[CharacterProfile],
        *,
        group_limit: int,
        include_characters: bool = False,
    ) -> tuple[list[YouTubeResult], list[InstagramResult]]:
        """Collect previously cached General (and optionally Character) hits at zero API cost."""
        yt_pool: list[YouTubeResult] = []
        ig_pool: list[InstagramResult] = []
        if self.cache is None:
            return yt_pool, ig_pool
        ig_provider = self.settings.resolve_instagram_provider_name()
        for candidate_mk in (media_key, f"kw:{normalized.casefold()}"):
            if not yt_pool:
                c_yt = self.cache.get(
                    SQLiteSearchCache.make_context_key(
                        "general",
                        candidate_mk,
                        "all",
                        "youtube",
                        "youtube_data_api_v3",
                        self.settings.default_max_results_per_platform,
                    )
                )
                if c_yt:
                    yt_pool.extend(YouTubePlatformResponse.model_validate(c_yt).results)
            if not ig_pool and ig_provider != "unconfigured":
                c_ig = self.cache.get(
                    SQLiteSearchCache.make_context_key(
                        "general",
                        candidate_mk,
                        "all",
                        "instagram",
                        ig_provider,
                        self.settings.default_max_results_per_platform,
                    )
                )
                if c_ig:
                    ig_pool.extend(InstagramPlatformResponse.model_validate(c_ig).results)

        if include_characters:
            for ch in characters:
                c_yt = self.cache.get(
                    SQLiteSearchCache.make_context_key(
                        "char", media_key, ch.character_id, "youtube", "youtube_data_api_v3", group_limit
                    )
                )
                if c_yt:
                    yt_pool.extend(YouTubePlatformResponse.model_validate(c_yt).results)
                if ig_provider != "unconfigured":
                    c_ig = self.cache.get(
                        SQLiteSearchCache.make_context_key(
                            "char", media_key, ch.character_id, "instagram", ig_provider, group_limit
                        )
                    )
                    if c_ig:
                        ig_pool.extend(InstagramPlatformResponse.model_validate(c_ig).results)

        return deduplicate_youtube_results(yt_pool), deduplicate_instagram_results(ig_pool)

    async def search_section(
        self,
        raw_query: str,
        *,
        scope: Literal["general", "characters", "duos"],
        tmdb_id: int | None = None,
        media_type: Literal["movie", "tv"] | None = None,
        max_results: int | None = None,
        max_groups: int | None = None,
        use_cache: bool = True,
    ) -> V2SectionSearchResponse:
        """Execute independent on-demand retrieval for one section (general, characters, or duos)."""
        started = time.perf_counter()
        normalized = normalize_user_query(raw_query)
        group_limit = max(1, min(20, max_results or self.settings.v2_group_max_results))
        general_limit = max(1, min(20, max_results or self.settings.default_max_results_per_platform))

        if scope == "general":
            budget = RequestBudget(
                self.settings,
                self.daily_tracker,
                youtube_limit=self.settings.youtube_max_queries_per_search,
                serper_limit=self.settings.instagram_max_queries_per_search,
            )
        else:
            budget = RequestBudget(self.settings, self.daily_tracker)

        semaphore = asyncio.Semaphore(self.settings.max_concurrent_requests)
        resolution, plan = await self.resolve_and_plan(
            normalized,
            tmdb_id=tmdb_id,
            media_type=media_type,
            use_cache=use_cache,
            budget=budget,
        )
        media = resolution.resolved_media
        media_key = _media_cache_key(normalized, media)
        abbrevs = plan.series_abbreviations
        seen_yt: set[str] = set()
        seen_ig: set[str] = set()
        query_lock = asyncio.Lock()

        if scope == "general":
            general_section = await self._run_general_section(
                normalized,
                media,
                series_abbreviations=abbrevs,
                max_results=general_limit,
                use_cache=use_cache,
                reuse_v1_cache=True,
                budget=budget,
                semaphore=semaphore,
                seen_yt_queries=seen_yt,
                seen_ig_queries=seen_ig,
                query_lock=query_lock,
            )
            return V2SectionSearchResponse(
                query=raw_query,
                normalized_query=normalized,
                scope="general",
                media_key=media_key,
                execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
                general=general_section,
                budget=budget.to_summary(),
                warnings=list(plan.warnings),
            )

        pool_yt, pool_ig = self._load_cached_pools(
            normalized,
            media_key,
            plan.characters,
            group_limit=group_limit,
            include_characters=(scope == "duos"),
        )
        ig_provider = self.settings.resolve_instagram_provider_name()

        if scope == "characters":
            batch_target = max(1, min(10, max_groups or self.settings.v2_auto_search_characters))
            selected_ids: set[str] = set()
            for ch in plan.characters:
                if len(selected_ids) >= batch_target:
                    break
                yt_hit = (
                    use_cache
                    and self.cache is not None
                    and self.cache.get(
                        SQLiteSearchCache.make_context_key(
                            "char", media_key, ch.character_id, "youtube", "youtube_data_api_v3", group_limit
                        )
                    )
                    is not None
                )
                ig_hit = (
                    ig_provider == "unconfigured"
                    or (
                        use_cache
                        and self.cache is not None
                        and self.cache.get(
                            SQLiteSearchCache.make_context_key(
                                "char", media_key, ch.character_id, "instagram", ig_provider, group_limit
                            )
                        )
                        is not None
                    )
                )
                if not (yt_hit and ig_hit):
                    selected_ids.add(ch.character_id)

            char_started = time.perf_counter()
            char_groups = (
                list(
                    await asyncio.gather(
                        *(
                            self._search_single_character(
                                ch,
                                media,
                                normalized,
                                pool_yt,
                                pool_ig,
                                series_abbreviations=abbrevs,
                                max_results=group_limit,
                                use_cache=use_cache,
                                budget=budget,
                                semaphore=semaphore,
                                allow_upstream=(ch.character_id in selected_ids),
                                max_upstream_calls=2,
                                seen_yt_queries=seen_yt,
                                seen_ig_queries=seen_ig,
                                query_lock=query_lock,
                            )
                            for ch in plan.characters
                        )
                    )
                )
                if plan.characters
                else []
            )
            section_chars = V2CharactersSection(
                status="available" if char_groups else "not_applicable",
                total_discovered=len(char_groups),
                searched_count=sum(1 for g in char_groups if g.group_status != GroupSearchStatus.PENDING),
                pending_count=sum(1 for g in char_groups if g.group_status == GroupSearchStatus.PENDING),
                execution_time_ms=round((time.perf_counter() - char_started) * 1000, 2),
                groups=char_groups,
                warnings=list(plan.warnings),
            )
            return V2SectionSearchResponse(
                query=raw_query,
                normalized_query=normalized,
                scope="characters",
                media_key=media_key,
                execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
                characters=section_chars,
                budget=budget.to_summary(),
                warnings=list(plan.warnings),
            )

        # scope == "duos"
        batch_target = max(1, min(6, max_groups or max(3, self.settings.v2_auto_search_pairs)))
        selected_pairs: set[str] = set()
        for pr in plan.pairs:
            if len(selected_pairs) >= batch_target:
                break
            yt_hit = (
                use_cache
                and self.cache is not None
                and self.cache.get(
                    SQLiteSearchCache.make_context_key(
                        "duo", media_key, pr.pair_id, "youtube", "youtube_data_api_v3", group_limit
                    )
                )
                is not None
            )
            ig_hit = (
                ig_provider == "unconfigured"
                or (
                    use_cache
                    and self.cache is not None
                    and self.cache.get(
                        SQLiteSearchCache.make_context_key(
                            "duo", media_key, pr.pair_id, "instagram", ig_provider, group_limit
                        )
                    )
                    is not None
                )
            )
            if not (yt_hit and ig_hit):
                selected_pairs.add(pr.pair_id)

        duo_started = time.perf_counter()
        duo_groups = (
            list(
                await asyncio.gather(
                    *(
                        self._search_single_duo(
                            pr,
                            plan.characters,
                            media,
                            normalized,
                            pool_yt,
                            pool_ig,
                            series_abbreviations=abbrevs,
                            max_results=group_limit,
                            use_cache=use_cache,
                            budget=budget,
                            semaphore=semaphore,
                            allow_upstream=(pr.pair_id in selected_pairs),
                            max_upstream_calls=2,
                            seen_yt_queries=seen_yt,
                            seen_ig_queries=seen_ig,
                            query_lock=query_lock,
                        )
                        for pr in plan.pairs
                    )
                )
            )
            if plan.pairs
            else []
        )
        section_duos = V2DuosSection(
            status=(
                "available"
                if duo_groups
                else ("unavailable" if plan.analysis_source != "tmdb_gemini" else "no_pairs")
            ),
            total_discovered=len(duo_groups),
            searched_count=sum(1 for g in duo_groups if g.group_status != GroupSearchStatus.PENDING),
            pending_count=sum(1 for g in duo_groups if g.group_status == GroupSearchStatus.PENDING),
            execution_time_ms=round((time.perf_counter() - duo_started) * 1000, 2),
            groups=duo_groups,
            warnings=(
                ["Intelligent duo recommendations unavailable; Gemini analysis did not succeed."]
                if (media is not None and not duo_groups and plan.analysis_source != "tmdb_gemini")
                else []
            ),
        )
        return V2SectionSearchResponse(
            query=raw_query,
            normalized_query=normalized,
            scope="duos",
            media_key=media_key,
            execution_time_ms=round((time.perf_counter() - started) * 1000, 2),
            duos=section_duos,
            budget=budget.to_summary(),
            warnings=list(plan.warnings),
        )
