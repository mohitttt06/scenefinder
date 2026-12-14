"""Benchmark and search accuracy evaluation runner for SceneFinder.

Usage:
    python scripts/benchmark.py --no-cache
"""

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import get_settings  # noqa: E402
from app.engine.search_service import SearchService  # noqa: E402

ACCURACY_TEST_QUERIES = [
    "Interstellar",
    "Breaking Bad",
    "Peaky Blinders",
    "The Dark Knight",
    "Mr. Robot",
    "Game of Thrones",
    "Fight Club",
    "Oppenheimer",
    "Stranger Things",
    "Andor",
    "Léon: The Professional",
    "Thomas Shelby",
    "Avatar",
    "XyzzyQwertNonExistentFilm99999",
]


async def run_benchmark(use_cache: bool) -> None:
    settings = get_settings()
    service = SearchService(settings)
    try:
        print(
            f"{'Query':<32} | {'YT Status':<18} | {'YT Raw/Uniq/Filt':<16} | "
            f"{'IG Status':<18} | {'IG Raw/Uniq/Filt':<16} | {'Total ms':>8}"
        )
        print("-" * 124)
        for q in ACCURACY_TEST_QUERIES:
            resp = await service.search(q, max_results=10, use_cache=use_cache)
            yt = resp.youtube
            ig = resp.instagram
            yt_counts = f"{yt.raw_count}/{yt.unique_count}/{yt.filtered_count}"
            ig_counts = f"{ig.raw_count}/{ig.unique_count}/{ig.filtered_count}"
            print(
                f"{q[:32]:<32} | {yt.status.value:<18} | {yt_counts:<16} | "
                f"{ig.status.value:<18} | {ig_counts:<16} | {resp.execution_time_ms:>8.1f}"
            )
    finally:
        await service.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SceneFinder search benchmark.")
    parser.add_argument("--no-cache", action="store_true", help="Bypass SQLite cache.")
    args = parser.parse_args()
    asyncio.run(run_benchmark(use_cache=not args.no_cache))


if __name__ == "__main__":
    main()
