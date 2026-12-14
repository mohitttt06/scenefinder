"""Web search API adapters (Serper, Tavily, Brave) for public Instagram discovery."""

import asyncio
import time
from abc import ABC, abstractmethod
from typing import Any

import httpx

from app.config import Settings
from app.engine.normalizer import normalize_for_matching, validate_and_normalize_instagram_url
from app.engine.query_generator import GeneratedQueries
from app.models import InstagramResult, PlatformStatus
from app.providers.base import ProviderFetchResult, request_json_with_retry, utc_now_iso

GENERIC_INSTAGRAM_TITLES = frozenset(
    {
        "instagram",
        "instagram reel",
        "instagram post",
        "login • instagram",
        "log in • instagram",
    }
)


def _extract_matching_hashtag(text: str | None, hashtags: list[str]) -> str | None:
    if not text:
        return None
    lower = text.lower()
    for tag in hashtags:
        if tag.lower() in lower:
            return tag
    return None


def _is_generic_title(title: str) -> bool:
    lower = title.strip().lower()
    return not lower or lower in GENERIC_INSTAGRAM_TITLES or lower.startswith("@")


def _snippet_continues_title(title: str, snippet: str) -> bool:
    """Return True only when snippet actually begins with the same caption prefix as title.

    Google frequently puts unrelated comments or 'More posts from user' grid captions
    into the snippet field for Instagram URLs. Rejecting non-matching snippets prevents
    displaying another post's caption under this permalink.
    """
    t_norm = normalize_for_matching(title)
    s_norm = normalize_for_matching(snippet)
    if not t_norm or not s_norm:
        return False
    prefix = t_norm[:24].strip()
    return len(prefix) >= 8 and s_norm.startswith(prefix)


def _build_instagram_result_from_web_hit(
    *,
    url: str,
    title: str | None,
    snippet: str | None,
    published_at: str | None,
    query: str,
    hashtags: list[str],
    provider_name: str,
    retrieved_at: str,
) -> InstagramResult | None:
    """Validate an Instagram permalink from a web search hit and normalize it."""
    normalized = validate_and_normalize_instagram_url(url)
    if not normalized:
        return None
    shortcode, content_type, canonical_url = normalized

    clean_snippet = snippet.strip() if isinstance(snippet, str) and snippet.strip() else ""
    clean_title = title.strip() if isinstance(title, str) and title.strip() else ""

    source_title: str | None = None
    if not _is_generic_title(clean_title):
        source_title = clean_title
        if clean_snippet and _snippet_continues_title(clean_title, clean_snippet) and len(clean_snippet) > len(clean_title):
            caption: str | None = clean_snippet
        else:
            # Prefer clean_title over unrelated/grid-polluted snippet
            caption = clean_title
    elif clean_snippet:
        caption = clean_snippet
    elif clean_title:
        caption = clean_title
    else:
        caption = None

    # Only attribute a matched hashtag if it actually appears in the clean caption/source_title
    matched_hashtag = _extract_matching_hashtag(caption, hashtags) or _extract_matching_hashtag(
        source_title, hashtags
    )

    return InstagramResult(
        media_id=shortcode,
        url=canonical_url,
        content_type=content_type,
        caption=caption,
        source_title=source_title,
        verification_status="unverified_search_index",
        matched_hashtag=matched_hashtag,
        matched_queries=[query],
        provider=provider_name,
        published_at=published_at,
        retrieved_at=retrieved_at,
    )


class BaseWebSearchInstagramProvider(ABC):
    """Base adapter for web search APIs discovering indexed Instagram posts/reels."""

    provider_name: str = "web_search"
    endpoint_url: str = ""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when required credentials are present."""

    @abstractmethod
    async def _execute_single_query(
        self,
        client: httpx.AsyncClient,
        query: str,
        hashtags: list[str],
    ) -> tuple[list[InstagramResult], int, PlatformStatus | None, str | None]:
        """Execute one web search query and return (normalized_results, raw_hit_count, err_status, err_msg)."""

    async def search(
        self,
        client: httpx.AsyncClient,
        queries: GeneratedQueries,
        semaphore: asyncio.Semaphore,
    ) -> ProviderFetchResult[InstagramResult]:
        """Run bounded concurrent web search queries for Instagram posts and reels."""
        started = time.perf_counter()
        if not self.is_configured():
            return ProviderFetchResult(
                status=PlatformStatus.MISSING_CREDENTIALS,
                provider=self.provider_name,
                message=f"Missing API credentials for Instagram web search provider '{self.provider_name}'.",
            )

        web_queries = queries.instagram_web_queries[: self.settings.instagram_max_queries_per_search]

        async def _run_bounded(q: str):
            async with semaphore:
                return await self._execute_single_query(client, q, queries.instagram_hashtags)

        outcomes = await asyncio.gather(*(_run_bounded(q) for q in web_queries))

        all_results: list[InstagramResult] = []
        raw_hits = 0
        errors: list[tuple[PlatformStatus, str]] = []
        for items, raw_count, err_status, err_msg in outcomes:
            raw_hits += raw_count
            all_results.extend(items)
            if err_status is not None and err_msg:
                errors.append((err_status, err_msg))

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        warnings: list[str] = [
            "Captions come from search-engine index metadata (unverified) and cover only publicly indexed Instagram posts and reels."
        ]

        if all_results:
            status = PlatformStatus.PARTIAL_RESULTS if errors else PlatformStatus.SUCCESS
            if errors:
                warnings.extend(msg for _, msg in errors)
            return ProviderFetchResult(
                status=status,
                provider=self.provider_name,
                items=all_results,
                warnings=warnings,
                queries_executed=web_queries,
                hashtags_used=queries.instagram_hashtags,
                raw_count=raw_hits,
                execution_time_ms=elapsed_ms,
            )

        if errors:
            first_status, first_msg = errors[0]
            return ProviderFetchResult(
                status=first_status,
                provider=self.provider_name,
                message=first_msg,
                warnings=warnings,
                queries_executed=web_queries,
                hashtags_used=queries.instagram_hashtags,
                raw_count=raw_hits,
                execution_time_ms=elapsed_ms,
            )

        return ProviderFetchResult(
            status=PlatformStatus.NO_RESULTS,
            provider=self.provider_name,
            message="No indexed Instagram post or reel permalinks matched this query.",
            warnings=warnings,
            queries_executed=web_queries,
            hashtags_used=queries.instagram_hashtags,
            raw_count=raw_hits,
            execution_time_ms=elapsed_ms,
        )


class SerperInstagramProvider(BaseWebSearchInstagramProvider):
    """Serper Google Search JSON API adapter."""

    provider_name = "serper"
    endpoint_url = "https://google.serper.dev/search"

    def is_configured(self) -> bool:
        return self.settings.serper_configured

    async def _execute_single_query(
        self,
        client: httpx.AsyncClient,
        query: str,
        hashtags: list[str],
    ) -> tuple[list[InstagramResult], int, PlatformStatus | None, str | None]:
        headers = {
            "X-API-KEY": self.settings.serper_api_key.strip(),
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "q": query,
            "num": self.settings.instagram_results_per_query,
        }
        _, payload, err_status, err_msg = await request_json_with_retry(
            client,
            "POST",
            self.endpoint_url,
            json_body=body,
            headers=headers,
            max_retries=self.settings.http_max_retries,
        )
        if err_status is not None or payload is None:
            return [], 0, err_status, err_msg

        organic = payload.get("organic", [])
        if not isinstance(organic, list):
            return [], 0, PlatformStatus.PROVIDER_ERROR, "Malformed Serper response ('organic' is not a list)."

        retrieved_at = utc_now_iso()
        results: list[InstagramResult] = []
        for entry in organic:
            if not isinstance(entry, dict):
                continue
            item = _build_instagram_result_from_web_hit(
                url=str(entry.get("link", "")),
                title=entry.get("title"),
                snippet=entry.get("snippet"),
                published_at=entry.get("date"),
                query=query,
                hashtags=hashtags,
                provider_name=self.provider_name,
                retrieved_at=retrieved_at,
            )
            if item:
                results.append(item)

        return results, len(organic), None, None


class TavilyInstagramProvider(BaseWebSearchInstagramProvider):
    """Tavily Search API adapter."""

    provider_name = "tavily"
    endpoint_url = "https://api.tavily.com/search"

    def is_configured(self) -> bool:
        return self.settings.tavily_configured

    async def _execute_single_query(
        self,
        client: httpx.AsyncClient,
        query: str,
        hashtags: list[str],
    ) -> tuple[list[InstagramResult], int, PlatformStatus | None, str | None]:
        body: dict[str, Any] = {
            "api_key": self.settings.tavily_api_key.strip(),
            "query": query,
            "search_depth": "basic",
            "max_results": self.settings.instagram_results_per_query,
            "include_domains": ["instagram.com", "www.instagram.com"],
        }
        _, payload, err_status, err_msg = await request_json_with_retry(
            client,
            "POST",
            self.endpoint_url,
            json_body=body,
            max_retries=self.settings.http_max_retries,
        )
        if err_status is not None or payload is None:
            return [], 0, err_status, err_msg

        hits = payload.get("results", [])
        if not isinstance(hits, list):
            return [], 0, PlatformStatus.PROVIDER_ERROR, "Malformed Tavily response ('results' is not a list)."

        retrieved_at = utc_now_iso()
        results: list[InstagramResult] = []
        for entry in hits:
            if not isinstance(entry, dict):
                continue
            item = _build_instagram_result_from_web_hit(
                url=str(entry.get("url", "")),
                title=entry.get("title"),
                snippet=entry.get("content"),
                published_at=entry.get("published_date"),
                query=query,
                hashtags=hashtags,
                provider_name=self.provider_name,
                retrieved_at=retrieved_at,
            )
            if item:
                results.append(item)

        return results, len(hits), None, None


class BraveInstagramProvider(BaseWebSearchInstagramProvider):
    """Brave Web Search API adapter."""

    provider_name = "brave"
    endpoint_url = "https://api.search.brave.com/res/v1/web/search"

    def is_configured(self) -> bool:
        return self.settings.brave_configured

    async def _execute_single_query(
        self,
        client: httpx.AsyncClient,
        query: str,
        hashtags: list[str],
    ) -> tuple[list[InstagramResult], int, PlatformStatus | None, str | None]:
        headers = {
            "X-Subscription-Token": self.settings.brave_api_key.strip(),
            "Accept": "application/json",
        }
        params: dict[str, Any] = {
            "q": query,
            "count": min(20, self.settings.instagram_results_per_query),
        }
        _, payload, err_status, err_msg = await request_json_with_retry(
            client,
            "GET",
            self.endpoint_url,
            params=params,
            headers=headers,
            max_retries=self.settings.http_max_retries,
        )
        if err_status is not None or payload is None:
            return [], 0, err_status, err_msg

        web_section = payload.get("web", {})
        if not isinstance(web_section, dict):
            return [], 0, PlatformStatus.PROVIDER_ERROR, "Malformed Brave response ('web' is not an object)."
        hits = web_section.get("results", [])
        if not isinstance(hits, list):
            return [], 0, PlatformStatus.PROVIDER_ERROR, "Malformed Brave response ('results' is not a list)."

        retrieved_at = utc_now_iso()
        results: list[InstagramResult] = []
        for entry in hits:
            if not isinstance(entry, dict):
                continue
            item = _build_instagram_result_from_web_hit(
                url=str(entry.get("url", "")),
                title=entry.get("title"),
                snippet=entry.get("description"),
                published_at=entry.get("page_age"),
                query=query,
                hashtags=hashtags,
                provider_name=self.provider_name,
                retrieved_at=retrieved_at,
            )
            if item:
                results.append(item)

        return results, len(hits), None, None
