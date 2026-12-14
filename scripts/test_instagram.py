"""Standalone Phase 1 Proof-of-Concept script for Instagram scenepack discovery.

Usage:
    python scripts/test_instagram.py "Breaking Bad"
    python scripts/test_instagram.py --all-titles
"""

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.engine.deduplication import deduplicate_instagram_results  # noqa: E402
from app.engine.query_generator import generate_queries  # noqa: E402
from app.engine.ranking import rank_instagram_results  # noqa: E402
from app.engine.relevance import filter_instagram_results  # noqa: E402
from app.providers.instagram import InstagramProviderRouter  # noqa: E402

DEFAULT_TEST_TITLES = [
    "Interstellar",
    "Breaking Bad",
    "Peaky Blinders",
    "The Dark Knight",
    "Mr. Robot",
    "Andor",
]


async def run_instagram_check(title: str, max_results: int = 10) -> None:
    settings = get_settings()
    queries = generate_queries(
        title,
        youtube_limit=settings.youtube_max_queries_per_search,
        instagram_web_limit=settings.instagram_max_queries_per_search,
    )
    router = InstagramProviderRouter(settings)
    semaphore = asyncio.Semaphore(settings.max_concurrent_requests)

    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        outcome = await router.search(client, queries, semaphore)

    deduped = deduplicate_instagram_results(outcome.items)
    filtered = filter_instagram_results(deduped, queries.normalized_query)
    ranked = rank_instagram_results(filtered, max_results)

    print("=" * 72)
    print(f"Query:               {title} (normalized: {queries.normalized_query})")
    print(f"Provider used:       {outcome.provider}")
    print(f"Retrieval status:    {outcome.status.value}")
    print(f"Hashtags generated:  {', '.join(queries.instagram_hashtags)}")
    print(f"Queries executed:    {outcome.queries_executed or queries.instagram_web_queries}")
    print(f"Raw hits / parsed:   {outcome.raw_count} raw hits -> {len(outcome.items)} valid IG permalinks")
    print(f"After deduplication: {len(deduped)}")
    print(f"After filtering:     {len(filtered)}")
    print(f"Execution time:      {outcome.execution_time_ms:.2f} ms")
    if outcome.message:
        print(f"Message / Error:     {outcome.message}")
    for w in outcome.warnings:
        print(f"Warning:             {w}")

    if ranked:
        print("\nTop Filtered Results:")
        for idx, item in enumerate(ranked, start=1):
            snippet = (item.caption or "").replace("\n", " ")[:140]
            print(
                f"  [{idx}] ({item.content_type.upper()}) {item.url}\n"
                f"      Score: {item.relevance_score} | Hashtag: {item.matched_hashtag or 'N/A'}\n"
                f"      Snippet: {snippet or '[No caption/snippet available]'}"
            )
    else:
        print("\nNo filtered Instagram results returned.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Test Instagram scenepack discovery.")
    parser.add_argument("title", nargs="?", help="Movie or web series title to search.")
    parser.add_argument(
        "--all-titles",
        action="store_true",
        help="Run across the standard benchmark title list.",
    )
    parser.add_argument("--max-results", type=int, default=10)
    args = parser.parse_args()

    if args.all_titles:
        titles = DEFAULT_TEST_TITLES
    elif args.title:
        titles = [args.title]
    else:
        parser.error("Provide a title or pass --all-titles.")
        return

    async def _run_all() -> None:
        for title in titles:
            await run_instagram_check(title, max_results=args.max_results)

    asyncio.run(_run_all())


if __name__ == "__main__":
    main()
