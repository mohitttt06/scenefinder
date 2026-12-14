"""Instagram discovery provider facade and official Meta Graph Hashtag adapter."""

import asyncio
import time
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings
from app.engine.normalizer import validate_and_normalize_instagram_url
from app.engine.query_generator import GeneratedQueries
from app.models import InstagramResult, ManualSearchAid, PlatformStatus
from app.providers.base import ProviderFetchResult, request_json_with_retry, utc_now_iso
from app.providers.web_search import (
    BraveInstagramProvider,
    SerperInstagramProvider,
    TavilyInstagramProvider,
)


class MetaGraphInstagramProvider:
    """Official Meta Graph API Instagram Hashtag Search adapter.

    Requires Business/Creator IG account + Meta App Review ('Instagram Public Content Access').
    Subject to Meta's 30 unique hashtags per 7-day rolling limit.
    """

    provider_name = "meta_graph"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_configured(self) -> bool:
        return self.settings.meta_graph_configured

    def _base_url(self) -> str:
        version = self.settings.meta_graph_api_version.strip() or "v22.0"
        return f"https://graph.facebook.com/{version}"

    async def _search_hashtag(
        self,
        client: httpx.AsyncClient,
        hashtag: str,
    ) -> tuple[list[InstagramResult], int, PlatformStatus | None, str | None]:
        clean_tag = hashtag.lstrip("#").strip()
        if not clean_tag:
            return [], 0, None, None

        token = self.settings.instagram_access_token.strip()
        ig_user_id = self.settings.instagram_business_account_id.strip()
        base = self._base_url()

        _, tag_payload, err_status, err_msg = await request_json_with_retry(
            client,
            "GET",
            f"{base}/ig_hashtag_search",
            params={
                "user_id": ig_user_id,
                "q": clean_tag,
                "access_token": token,
            },
            max_retries=self.settings.http_max_retries,
        )
        if err_status is not None or tag_payload is None:
            return [], 0, err_status, _sanitize_meta_error(tag_payload, err_msg)

        data = tag_payload.get("data", [])
        if not isinstance(data, list) or not data:
            return [], 0, None, None

        hashtag_id = data[0].get("id")
        if not hashtag_id:
            return [], 0, None, None

        fields = "id,caption,media_type,permalink,timestamp"
        results: list[InstagramResult] = []
        raw_count = 0
        retrieved_at = utc_now_iso()

        for edge in ("top_media", "recent_media"):
            _, media_payload, m_err_status, m_err_msg = await request_json_with_retry(
                client,
                "GET",
                f"{base}/{hashtag_id}/{edge}",
                params={
                    "user_id": ig_user_id,
                    "fields": fields,
                    "limit": min(25, self.settings.instagram_results_per_query),
                    "access_token": token,
                },
                max_retries=self.settings.http_max_retries,
            )
            if m_err_status is not None or media_payload is None:
                if results:
                    return results, raw_count, None, None
                return [], raw_count, m_err_status, _sanitize_meta_error(media_payload, m_err_msg)

            media_items = media_payload.get("data", [])
            if not isinstance(media_items, list):
                continue
            raw_count += len(media_items)
            for item in media_items:
                if not isinstance(item, dict):
                    continue
                permalink = str(item.get("permalink", ""))
                normalized = validate_and_normalize_instagram_url(permalink)
                if not normalized:
                    continue
                shortcode, content_type, canonical_url = normalized
                results.append(
                    InstagramResult(
                        media_id=shortcode,
                        url=canonical_url,
                        content_type=content_type,
                        caption=item.get("caption"),
                        source_title=item.get("caption"),
                        verification_status="verified_api",
                        matched_hashtag=f"#{clean_tag}",
                        matched_queries=[f"#{clean_tag}"],
                        provider=self.provider_name,
                        published_at=item.get("timestamp"),
                        retrieved_at=retrieved_at,
                    )
                )

        return results, raw_count, None, None

    async def search(
        self,
        client: httpx.AsyncClient,
        queries: GeneratedQueries,
        semaphore: asyncio.Semaphore,
    ) -> ProviderFetchResult[InstagramResult]:
        started = time.perf_counter()
        if not self.is_configured():
            return ProviderFetchResult(
                status=PlatformStatus.MISSING_CREDENTIALS,
                provider=self.provider_name,
                message=(
                    "Meta Instagram Hashtag Search requires INSTAGRAM_ACCESS_TOKEN and "
                    "INSTAGRAM_BUSINESS_ACCOUNT_ID with approved Instagram Public Content Access."
                ),
            )

        # Conserve Meta's 30-unique-hashtags-per-7-days quota: query at most 2 hashtags per search
        target_tags = queries.instagram_hashtags[: min(2, self.settings.instagram_max_queries_per_search)]

        async def _run_bounded(tag: str):
            async with semaphore:
                return await self._search_hashtag(client, tag)

        outcomes = await asyncio.gather(*(_run_bounded(tag) for tag in target_tags))

        all_results: list[InstagramResult] = []
        raw_hits = 0
        errors: list[tuple[PlatformStatus, str]] = []
        for items, raw_count, err_status, err_msg in outcomes:
            raw_hits += raw_count
            all_results.extend(items)
            if err_status is not None and err_msg:
                errors.append((err_status, err_msg))

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        warnings = [
            "Meta Hashtag Search API enforces a rolling limit of 30 unique hashtags per 7-day window per account."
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
                queries_executed=target_tags,
                hashtags_used=target_tags,
                raw_count=raw_hits,
                execution_time_ms=elapsed_ms,
            )

        if errors:
            return ProviderFetchResult(
                status=errors[0][0],
                provider=self.provider_name,
                message=errors[0][1],
                warnings=warnings,
                queries_executed=target_tags,
                hashtags_used=target_tags,
                raw_count=raw_hits,
                execution_time_ms=elapsed_ms,
            )

        return ProviderFetchResult(
            status=PlatformStatus.NO_RESULTS,
            provider=self.provider_name,
            message="No Instagram posts or reels found for the searched hashtags.",
            warnings=warnings,
            queries_executed=target_tags,
            hashtags_used=target_tags,
            raw_count=raw_hits,
            execution_time_ms=elapsed_ms,
        )


def _sanitize_meta_error(payload: dict[str, Any] | None, fallback: str | None) -> str:
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        err = payload["error"]
        code = err.get("code")
        msg = str(err.get("message", ""))
        if code in (4, 17, 32, 613):
            return f"Meta Graph API rate/hashtag limit reached (code {code})."
        if msg:
            return f"Meta Graph API error (code {code}): {msg[:180]}"
    return fallback or "Meta Graph API request failed."


def build_manual_search_aids(hashtags: list[str]) -> list[ManualSearchAid]:
    """Generate optional manual Instagram hashtag search links (never returned as automated results)."""
    aids: list[ManualSearchAid] = []
    for tag in hashtags:
        clean = tag.lstrip("#").strip()
        if clean:
            aids.append(
                ManualSearchAid(
                    hashtag=f"#{clean}",
                    url=f"https://www.instagram.com/explore/tags/{quote(clean)}/",
                )
            )
    return aids


class InstagramProviderRouter:
    """Routes Instagram discovery to the selected configured adapter."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._adapters = {
            "meta_graph": MetaGraphInstagramProvider(settings),
            "serper": SerperInstagramProvider(settings),
            "tavily": TavilyInstagramProvider(settings),
            "brave": BraveInstagramProvider(settings),
        }

    async def search(
        self,
        client: httpx.AsyncClient,
        queries: GeneratedQueries,
        semaphore: asyncio.Semaphore,
    ) -> ProviderFetchResult[InstagramResult]:
        provider_name = self.settings.resolve_instagram_provider_name()
        adapter = self._adapters.get(provider_name)
        if adapter is None:
            return ProviderFetchResult(
                status=PlatformStatus.MISSING_CREDENTIALS,
                provider="unconfigured",
                message=(
                    "Instagram automated retrieval requires a configured provider key. "
                    "Instagram blocks unauthenticated automated scraping on public pages. "
                    "Set SERPER_API_KEY (2,500 free queries), TAVILY_API_KEY (1,000/mo free), "
                    "BRAVE_API_KEY, or Meta Graph API credentials in .env."
                ),
                hashtags_used=queries.instagram_hashtags,
                warnings=[
                    "Direct unauthenticated scraping of instagram.com/popular/ and /explore/tags/ is disallowed by Instagram and returns login-gated HTML."
                ],
            )
        return await adapter.search(client, queries, semaphore)
