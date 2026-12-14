"""Live integration tests against real upstream APIs (only run when credentials exist)."""

import os

import pytest

from app.config import get_settings
from app.engine.search_service import SearchService
from app.models import PlatformStatus


def _has_youtube_key() -> bool:
    return bool(os.getenv("YOUTUBE_API_KEY") or get_settings().youtube_configured)


def _has_instagram_key() -> bool:
    s = get_settings()
    return s.resolve_instagram_provider_name() != "unconfigured"


@pytest.mark.asyncio
@pytest.mark.skipif(not _has_youtube_key(), reason="YOUTUBE_API_KEY not configured")
async def test_live_youtube_discovery():
    settings = get_settings()
    service = SearchService(settings)
    try:
        res = await service.search("Interstellar", max_results=5, use_cache=False)
        assert res.youtube.status in (PlatformStatus.SUCCESS, PlatformStatus.PARTIAL_RESULTS)
        assert len(res.youtube.results) > 0
        assert all(r.url.startswith("https://www.youtube.com/watch?v=") for r in res.youtube.results)
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.skipif(not _has_instagram_key(), reason="No Instagram provider credentials configured")
async def test_live_instagram_discovery():
    settings = get_settings()
    service = SearchService(settings)
    try:
        res = await service.search("Breaking Bad", max_results=5, use_cache=False)
        assert res.instagram.status in (
            PlatformStatus.SUCCESS,
            PlatformStatus.PARTIAL_RESULTS,
            PlatformStatus.NO_RESULTS,
        )
        for item in res.instagram.results:
            assert item.url.startswith("https://www.instagram.com/")
            assert "/p/" in item.url or "/reel/" in item.url
    finally:
        await service.close()
