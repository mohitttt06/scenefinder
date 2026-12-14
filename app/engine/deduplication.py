"""Platform-specific deduplication preserving metadata and provenance."""

from app.models import InstagramResult, YouTubeResult


def deduplicate_youtube_results(results: list[YouTubeResult]) -> list[YouTubeResult]:
    """Deduplicate YouTube results strictly by canonical video_id (never by title)."""
    by_id: dict[str, YouTubeResult] = {}

    for item in results:
        existing = by_id.get(item.video_id)
        if existing is None:
            by_id[item.video_id] = item.model_copy(deep=True)
            continue

        merged_queries = list(dict.fromkeys([*existing.matched_queries, *item.matched_queries]))
        merged_claims = list(dict.fromkeys([*existing.claimed_quality, *item.claimed_quality]))

        by_id[item.video_id] = existing.model_copy(
            update={
                "description": existing.description or item.description,
                "channel_name": existing.channel_name or item.channel_name,
                "thumbnail_url": existing.thumbnail_url or item.thumbnail_url,
                "duration_seconds": (
                    existing.duration_seconds
                    if existing.duration_seconds is not None
                    else item.duration_seconds
                ),
                "duration_formatted": existing.duration_formatted or item.duration_formatted,
                "definition": existing.definition or item.definition,
                "claimed_quality": merged_claims,
                "published_at": existing.published_at or item.published_at,
                "view_count": (
                    existing.view_count if existing.view_count is not None else item.view_count
                ),
                "matched_queries": merged_queries,
            }
        )

    return list(by_id.values())


def deduplicate_instagram_results(results: list[InstagramResult]) -> list[InstagramResult]:
    """Deduplicate Instagram results strictly by canonical media_id (shortcode)."""
    by_id: dict[str, InstagramResult] = {}

    for item in results:
        existing = by_id.get(item.media_id)
        if existing is None:
            by_id[item.media_id] = item.model_copy(deep=True)
            continue

        merged_queries = list(dict.fromkeys([*existing.matched_queries, *item.matched_queries]))

        # Prefer verified API caption; otherwise prefer longer/more informative caption
        if item.verification_status == "verified_api" and existing.verification_status != "verified_api":
            best_caption = item.caption or existing.caption
            best_source_title = item.source_title or existing.source_title
            best_verification = "verified_api"
        else:
            best_caption = existing.caption
            if item.caption and (not best_caption or len(item.caption) > len(best_caption)):
                best_caption = item.caption
            best_source_title = existing.source_title or item.source_title
            best_verification = (
                "verified_api"
                if "verified_api" in (existing.verification_status, item.verification_status)
                else "unverified_search_index"
            )

        # Prefer reel label if either permalink is a reel
        best_type = "reel" if "reel" in (existing.content_type, item.content_type) else "post"
        best_url = item.url if item.content_type == "reel" and existing.content_type != "reel" else existing.url

        by_id[item.media_id] = existing.model_copy(
            update={
                "url": best_url,
                "content_type": best_type,
                "caption": best_caption,
                "source_title": best_source_title,
                "verification_status": best_verification,
                "matched_hashtag": existing.matched_hashtag or item.matched_hashtag,
                "matched_queries": merged_queries,
                "published_at": existing.published_at or item.published_at,
            }
        )

    return list(by_id.values())
