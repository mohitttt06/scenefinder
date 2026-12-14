"""Standalone CLI script to verify YouTube Data API v3 scenepack retrieval.

Usage:
    python scripts/test_youtube.py "Breaking Bad"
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
from app.engine.deduplication import deduplicate_youtube_results  # noqa: E402
from app.engine.query_generator import generate_queries  # noqa: E402
from app.engine.ranking import rank_youtube_results  # noqa: E402
from app.engine.relevance import filter_youtube_results  # noqa: E402
from app.providers.youtube import YouTubeProvider  # noqa: E402


async def run_youtube_check(title: str, max_results: int = 10) -> None:
    settings = get_settings()
    queries = generate_queries(
        title,
        youtube_limit=settings.youtube_max_queries_per_search,
        instagram_web_limit=settings.instagram_max_queries_per_search,
    )
    provider = YouTubeProvider(settings)
    semaphore = asyncio.Semaphore(settings.max_concurrent_requests)

    async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as client:
        outcome = await provider.search(client, queries, semaphore)

    deduped = deduplicate_youtube_results(outcome.items)
    filtered = filter_youtube_results(deduped, queries.normalized_query)
    ranked = rank_youtube_results(filtered, max_results)

    print("=" * 72)
    print(f"Query:               {title} (normalized: {queries.normalized_query})")
    print(f"Provider:            {outcome.provider}")
    print(f"Status:              {outcome.status.value}")
    print(f"Queries executed:    {outcome.queries_executed or queries.youtube_queries}")
    print(f"Raw items:           {outcome.raw_count}")
    print(f"After deduplication: {len(deduped)}")
    print(f"After filtering:     {len(filtered)}")
    print(f"Execution time:      {outcome.execution_time_ms:.2f} ms")
    if outcome.message:
        print(f"Message / Error:     {outcome.message}")
    for w in outcome.warnings:
        print(f"Warning:             {w}")

    if ranked:
        print("\nTop Ranked Results:")
        for idx, item in enumerate(ranked, start=1):
            claims = ", ".join(item.claimed_quality) if item.claimed_quality else "None"
            print(
                f"  [{idx}] {item.title}\n"
                f"      URL: {item.url}\n"
                f"      Channel: {item.channel_name or 'Unknown'} | "
                f"Duration: {item.duration_formatted or 'N/A'} | "
                f"YouTube Flag: {(item.definition or 'unknown').upper()} | "
                f"Claims: {claims}\n"
                f"      Score: {item.relevance_score} | Reasons: {'; '.join(item.match_reasons)}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Test YouTube scenepack discovery.")
    parser.add_argument("title", help="Movie or web series title to search.")
    parser.add_argument("--max-results", type=int, default=10)
    args = parser.parse_args()
    asyncio.run(run_youtube_check(args.title, max_results=args.max_results))


if __name__ == "__main__":
    main()
