"""Dynamic, template-driven search query and hashtag generation."""

from dataclasses import dataclass

from app.engine.normalizer import build_hashtag_slug, normalize_user_query

YOUTUBE_QUERY_TEMPLATES: tuple[str, ...] = (
    "{title} scenepack",
    "{title} scene pack",
    "{title} 4k scenepack",
    "{title} clips for editing",
    "{title} raw clips",
)

INSTAGRAM_HASHTAG_SUFFIXES: tuple[str, ...] = (
    "scenepack",
    "scenepacks",
    "scenes",
    "clips",
)

INSTAGRAM_WEB_QUERY_TEMPLATES: tuple[str, ...] = (
    'site:instagram.com/p/ intitle:"{title}" (intitle:scenepack OR intitle:"scene pack")',
    'site:instagram.com/reel/ intitle:"{title}" (intitle:scenepack OR intitle:"scene pack")',
    'site:instagram.com/p/ intitle:"{title}" "{hashtag_main}"',
    'site:instagram.com/reel/ intitle:"{title}" "{hashtag_main}"',
    'site:instagram.com/p/ intitle:"{title}" intitle:clips',
)


@dataclass(frozen=True)
class GeneratedQueries:
    """All generated, deduplicated queries for a user input."""

    raw_query: str
    normalized_query: str
    hashtag_slug: str
    youtube_queries: list[str]
    instagram_hashtags: list[str]
    instagram_web_queries: list[str]


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.strip().casefold()
        if key and key not in seen:
            seen.add(key)
            result.append(item.strip())
    return result


def generate_queries(
    raw_query: str,
    youtube_limit: int = 2,
    instagram_web_limit: int = 3,
    hashtag_limit: int = 4,
) -> GeneratedQueries:
    """Generate normalized, deduplicated YouTube, hashtag, and Instagram web search queries."""
    normalized = normalize_user_query(raw_query)
    slug = build_hashtag_slug(normalized)

    yt_candidates = [tpl.format(title=normalized) for tpl in YOUTUBE_QUERY_TEMPLATES]
    youtube_queries = _dedupe_preserve_order(yt_candidates)[: max(1, youtube_limit)]

    hashtags: list[str] = []
    if slug:
        hashtags = [f"#{slug}{suffix}" for suffix in INSTAGRAM_HASHTAG_SUFFIXES]
    hashtags = _dedupe_preserve_order(hashtags)[: max(1, hashtag_limit)]

    hashtag_main = hashtags[0].lstrip("#") if hashtags else f"{normalized} scenepack"
    ig_web_candidates = [
        tpl.format(title=normalized, hashtag_main=hashtag_main)
        for tpl in INSTAGRAM_WEB_QUERY_TEMPLATES
    ]
    instagram_web_queries = _dedupe_preserve_order(ig_web_candidates)[
        : max(1, instagram_web_limit)
    ]

    return GeneratedQueries(
        raw_query=raw_query,
        normalized_query=normalized,
        hashtag_slug=slug,
        youtube_queries=youtube_queries,
        instagram_hashtags=hashtags,
        instagram_web_queries=instagram_web_queries,
    )
