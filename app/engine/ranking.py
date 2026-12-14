"""Quality-aware ranking for filtered YouTube and Instagram scenepack results."""

from app.models import InstagramResult, YouTubeResult


def _youtube_rank_key(item: YouTubeResult) -> tuple[float, int, int, int, str]:
    """Compute deterministic sort key prioritizing relevance, scenepack utility, and quality signals."""
    quality_bonus = 0.0
    reasons = list(item.match_reasons)

    if item.definition == "hd":
        quality_bonus += 0.6
    if item.claimed_quality:
        quality_bonus += min(1.2, 0.35 * len(item.claimed_quality))

    # Useful scenepack duration preference (20 seconds to 30 minutes)
    duration_bonus = 0.0
    if item.duration_seconds is not None:
        if 20 <= item.duration_seconds <= 1800:
            duration_bonus = 0.6
        elif item.duration_seconds > 5400:
            # Very long (>90 min) uploads are often full episodes/movies or huge compilations
            duration_bonus = -0.4

    combined_score = item.relevance_score + quality_bonus + duration_bonus
    is_hd = 1 if item.definition == "hd" else 0
    claims_count = len(item.claimed_quality)
    query_hits = len(item.matched_queries)
    return (combined_score, is_hd, claims_count, query_hits, item.video_id)


def rank_youtube_results(results: list[YouTubeResult], limit: int) -> list[YouTubeResult]:
    """Rank YouTube scenepack results descending and enforce max limit."""
    ranked = sorted(results, key=_youtube_rank_key, reverse=True)
    return ranked[: max(1, limit)]


def _instagram_rank_key(item: InstagramResult) -> tuple[float, int, int, str]:
    """Compute deterministic sort key for Instagram posts/reels."""
    type_bonus = 0.25 if item.content_type == "reel" else 0.0
    caption_bonus = 0.3 if item.caption and len(item.caption) > 30 else 0.0
    combined_score = item.relevance_score + type_bonus + caption_bonus
    has_hashtag = 1 if item.matched_hashtag else 0
    query_hits = len(item.matched_queries)
    return (combined_score, has_hashtag, query_hits, item.media_id)


def rank_instagram_results(results: list[InstagramResult], limit: int) -> list[InstagramResult]:
    """Rank Instagram scenepack results descending and enforce max limit."""
    ranked = sorted(results, key=_instagram_rank_key, reverse=True)
    return ranked[: max(1, limit)]
