"""Official YouTube Data API v3 retrieval provider."""

import asyncio
import html
import re
import time
from typing import Any, Literal

import httpx

from app.config import Settings
from app.engine.normalizer import (
    is_safe_http_url,
    parse_iso8601_duration,
    validate_and_normalize_youtube_url,
)
from app.engine.query_generator import GeneratedQueries
from app.models import PlatformStatus, YouTubeResult
from app.providers.base import ProviderFetchResult, request_json_with_retry, utc_now_iso

YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"

CLAIMED_QUALITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("4K (creator-claimed)", re.compile(r"(?:^|\b)(4k|2160p|uhd)(?=[\s\W]|60|fps|\d|$)", re.IGNORECASE)),
    ("1080p (creator-claimed)", re.compile(r"(?:^|\b)(1080p|full\s*hd|fhd)(?=[\s\W]|60|fps|\d|$)", re.IGNORECASE)),
    ("60fps (creator-claimed)", re.compile(r"(?:^|\b|[kp])(60\s*fps|60p)\b", re.IGNORECASE)),
    ("No Watermark (creator-claimed)", re.compile(r"\b(no\s*watermark|watermark\s*free)\b", re.IGNORECASE)),
    ("No Subtitles (creator-claimed)", re.compile(r"\b(no\s*sub(?:title)?s?|subless)\b", re.IGNORECASE)),
    ("Twixtor (creator-claimed)", re.compile(r"\btwixtor\b", re.IGNORECASE)),
)


def extract_claimed_quality(title: str, description: str | None) -> list[str]:
    """Extract creator-reported quality phrases without claiming verification."""
    combined = f"{title} {description or ''}"
    claims: list[str] = []
    for label, pattern in CLAIMED_QUALITY_PATTERNS:
        if pattern.search(combined):
            claims.append(label)
    return claims


def _pick_thumbnail_url(thumbnails: dict[str, Any] | None) -> str | None:
    if not isinstance(thumbnails, dict):
        return None
    for key in ("high", "medium", "default", "standard"):
        entry = thumbnails.get(key)
        if isinstance(entry, dict):
            url = entry.get("url")
            if is_safe_http_url(url):
                return str(url)
    return None


def _parse_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
        return parsed if parsed >= 0 else None
    except (TypeError, ValueError):
        return None


def _map_youtube_error(
    status_code: int | None,
    payload: dict[str, Any] | None,
    fallback_status: PlatformStatus,
    fallback_msg: str,
) -> tuple[PlatformStatus, str]:
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        err = payload["error"]
        errors_list = err.get("errors")
        reason = ""
        if isinstance(errors_list, list) and errors_list and isinstance(errors_list[0], dict):
            reason = str(errors_list[0].get("reason", ""))
        if reason in {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}:
            return (
                PlatformStatus.RATE_LIMITED,
                "YouTube Data API v3 daily quota or rate limit exceeded.",
            )
        if reason in {"keyInvalid", "accessNotConfigured", "ipRefererBlocked", "forbidden"}:
            return (
                PlatformStatus.ACCESS_RESTRICTED,
                f"YouTube Data API v3 rejected credentials or project access ({reason}).",
            )
    if status_code == 429:
        return PlatformStatus.RATE_LIMITED, fallback_msg
    return fallback_status, fallback_msg


class YouTubeProvider:
    """Retrieves scenepack candidates using YouTube Data API v3."""

    provider_name = "youtube_data_api_v3"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_configured(self) -> bool:
        return self.settings.youtube_configured

    async def _search_query(
        self,
        client: httpx.AsyncClient,
        query: str,
    ) -> tuple[list[tuple[str, dict[str, Any]]], PlatformStatus | None, str | None]:
        params = {
            "part": "snippet",
            "type": "video",
            "order": "relevance",
            "maxResults": self.settings.youtube_results_per_query,
            "q": query,
            "key": self.settings.youtube_api_key.strip(),
        }
        status_code, payload, err_status, err_msg = await request_json_with_retry(
            client,
            "GET",
            YOUTUBE_SEARCH_URL,
            params=params,
            max_retries=self.settings.http_max_retries,
        )
        if err_status is not None or payload is None:
            mapped_status, mapped_msg = _map_youtube_error(
                status_code, payload, err_status or PlatformStatus.PROVIDER_ERROR, err_msg or "YouTube search failed."
            )
            return [], mapped_status, mapped_msg

        items = payload.get("items", [])
        if not isinstance(items, list):
            return [], PlatformStatus.PROVIDER_ERROR, "Malformed YouTube search.list response ('items' is not a list)."

        hits: list[tuple[str, dict[str, Any]]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            id_obj = item.get("id")
            if not isinstance(id_obj, dict):
                continue
            raw_vid = id_obj.get("videoId")
            if not isinstance(raw_vid, str):
                continue
            normalized = validate_and_normalize_youtube_url(raw_vid)
            if not normalized:
                continue
            video_id, _ = normalized
            hits.append((video_id, item))
        return hits, None, None

    async def _fetch_video_details(
        self,
        client: httpx.AsyncClient,
        video_ids: list[str],
    ) -> tuple[dict[str, dict[str, Any]], str | None]:
        """Batch fetch videos.list metadata (max 50 IDs per request)."""
        if not video_ids:
            return {}, None

        details_by_id: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []

        for start in range(0, len(video_ids), 50):
            batch = video_ids[start : start + 50]
            params = {
                "part": "snippet,contentDetails,statistics",
                "id": ",".join(batch),
                "key": self.settings.youtube_api_key.strip(),
            }
            status_code, payload, err_status, err_msg = await request_json_with_retry(
                client,
                "GET",
                YOUTUBE_VIDEOS_URL,
                params=params,
                max_retries=self.settings.http_max_retries,
            )
            if err_status is not None or payload is None:
                _, mapped_msg = _map_youtube_error(
                    status_code,
                    payload,
                    err_status or PlatformStatus.PROVIDER_ERROR,
                    err_msg or "YouTube videos.list enrichment failed.",
                )
                warnings.append(mapped_msg)
                continue

            items = payload.get("items", [])
            if not isinstance(items, list):
                warnings.append("Malformed YouTube videos.list response.")
                continue
            for entry in items:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    details_by_id[entry["id"]] = entry

        return details_by_id, "; ".join(warnings) if warnings else None

    async def search(
        self,
        client: httpx.AsyncClient,
        queries: GeneratedQueries,
        semaphore: asyncio.Semaphore,
    ) -> ProviderFetchResult[YouTubeResult]:
        started = time.perf_counter()
        if not self.is_configured():
            return ProviderFetchResult(
                status=PlatformStatus.MISSING_CREDENTIALS,
                provider=self.provider_name,
                message=(
                    "YouTube retrieval requires YOUTUBE_API_KEY in .env "
                    "(Google Cloud Console -> YouTube Data API v3)."
                ),
            )

        yt_queries = queries.youtube_queries[: self.settings.youtube_max_queries_per_search]

        async def _run_bounded(q: str):
            async with semaphore:
                return q, await self._search_query(client, q)

        outcomes = await asyncio.gather(*(_run_bounded(q) for q in yt_queries))

        raw_entries: list[tuple[str, str, dict[str, Any]]] = []
        unique_ids: list[str] = []
        seen_ids: set[str] = set()
        errors: list[tuple[PlatformStatus, str]] = []

        for query_str, (hits, err_status, err_msg) in outcomes:
            if err_status is not None and err_msg:
                errors.append((err_status, err_msg))
            for video_id, item in hits:
                raw_entries.append((query_str, video_id, item))
                if video_id not in seen_ids:
                    seen_ids.add(video_id)
                    unique_ids.append(video_id)

        warnings: list[str] = []
        details_by_id: dict[str, dict[str, Any]] = {}
        if unique_ids:
            details_by_id, enrich_warning = await self._fetch_video_details(client, unique_ids)
            if enrich_warning:
                warnings.append(enrich_warning)

        retrieved_at = utc_now_iso()
        results: list[YouTubeResult] = []
        for query_str, video_id, search_item in raw_entries:
            detail_item = details_by_id.get(video_id, {})
            snippet = detail_item.get("snippet") or search_item.get("snippet") or {}
            if not isinstance(snippet, dict):
                snippet = {}

            title = html.unescape(str(snippet.get("title") or "")).strip()
            if not title:
                continue
            raw_desc = snippet.get("description")
            description = html.unescape(str(raw_desc)).strip() if raw_desc else None
            channel_name = html.unescape(str(snippet.get("channelTitle"))).strip() if snippet.get("channelTitle") else None
            published_at = str(snippet.get("publishedAt")) if snippet.get("publishedAt") else None
            thumbnail_url = _pick_thumbnail_url(snippet.get("thumbnails"))

            content_details = detail_item.get("contentDetails") or {}
            if not isinstance(content_details, dict):
                content_details = {}
            duration_seconds, duration_formatted = parse_iso8601_duration(content_details.get("duration"))

            raw_def = str(content_details.get("definition", "")).lower()
            definition: Literal["hd", "sd"] | None = raw_def if raw_def in ("hd", "sd") else None

            statistics = detail_item.get("statistics") or {}
            if not isinstance(statistics, dict):
                statistics = {}
            view_count = _parse_int(statistics.get("viewCount"))

            normalized = validate_and_normalize_youtube_url(video_id)
            if not normalized:
                continue
            _, canonical_url = normalized

            results.append(
                YouTubeResult(
                    video_id=video_id,
                    url=canonical_url,
                    title=title,
                    description=description,
                    channel_name=channel_name,
                    thumbnail_url=thumbnail_url,
                    duration_seconds=duration_seconds,
                    duration_formatted=duration_formatted,
                    definition=definition,
                    claimed_quality=extract_claimed_quality(title, description),
                    published_at=published_at,
                    view_count=view_count,
                    matched_queries=[query_str],
                    retrieved_at=retrieved_at,
                )
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

        if results:
            status = PlatformStatus.PARTIAL_RESULTS if errors else PlatformStatus.SUCCESS
            if errors:
                warnings.extend(msg for _, msg in errors)
            return ProviderFetchResult(
                status=status,
                provider=self.provider_name,
                items=results,
                warnings=warnings,
                queries_executed=yt_queries,
                raw_count=len(raw_entries),
                execution_time_ms=elapsed_ms,
            )

        if errors:
            return ProviderFetchResult(
                status=errors[0][0],
                provider=self.provider_name,
                message=errors[0][1],
                warnings=warnings,
                queries_executed=yt_queries,
                raw_count=len(raw_entries),
                execution_time_ms=elapsed_ms,
            )

        return ProviderFetchResult(
            status=PlatformStatus.NO_RESULTS,
            provider=self.provider_name,
            message="No YouTube videos found for this query.",
            warnings=warnings,
            queries_executed=yt_queries,
            raw_count=len(raw_entries),
            execution_time_ms=elapsed_ms,
        )
