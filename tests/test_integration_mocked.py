"""Mocked integration tests for SearchService and FastAPI endpoints."""

import json
from typing import Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.engine.search_service import SearchService
from app.main import create_app
from app.models import PlatformStatus
from app.storage.cache import SQLiteSearchCache


def _build_settings(tmp_path, **overrides) -> Settings:
    defaults = {
        "youtube_api_key": "fake-yt-key-secret",
        "serper_api_key": "fake-serper-key-secret",
        "instagram_provider": "serper",
        "youtube_max_queries_per_search": 1,
        "instagram_max_queries_per_search": 1,
        "http_max_retries": 0,
        "cache_enabled": True,
        "cache_db_path": str(tmp_path / "test_cache.db"),
        "cache_ttl_seconds": 300,
    }
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.mark.asyncio
async def test_concurrent_success_and_caching(tmp_path):
    call_counts = {"yt_search": 0, "yt_videos": 0, "serper": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "googleapis.com/youtube/v3/search" in url:
            call_counts["yt_search"] += 1
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": {"videoId": "ytVid123456"},
                            "snippet": {
                                "title": "Breaking Bad 4K Scenepack | Clips for Edits",
                                "description": "Clean clips no watermark",
                                "channelTitle": "PackHub",
                                "publishedAt": "2025-05-01T00:00:00Z",
                                "thumbnails": {
                                    "high": {"url": "https://i.ytimg.com/vi/ytVid123456/hqdefault.jpg"}
                                },
                            },
                        },
                        {
                            "id": {"videoId": "ytBad999999"},
                            "snippet": {
                                "title": "Breaking Bad Ending Explained Movie Review",
                                "description": "Analysis",
                                "channelTitle": "Reviewer",
                            },
                        },
                    ]
                },
            )
        if "googleapis.com/youtube/v3/videos" in url:
            call_counts["yt_videos"] += 1
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "ytVid123456",
                            "snippet": {
                                "title": "Breaking Bad 4K Scenepack | Clips for Edits",
                                "description": "Clean clips no watermark",
                                "channelTitle": "PackHub",
                                "thumbnails": {
                                    "high": {"url": "https://i.ytimg.com/vi/ytVid123456/hqdefault.jpg"}
                                },
                            },
                            "contentDetails": {"duration": "PT3M15S", "definition": "hd"},
                            "statistics": {"viewCount": "45000"},
                        },
                        {
                            "id": "ytBad999999",
                            "snippet": {
                                "title": "Breaking Bad Ending Explained Movie Review",
                                "description": "Analysis",
                                "channelTitle": "Reviewer",
                            },
                            "contentDetails": {"duration": "PT12M00S", "definition": "hd"},
                            "statistics": {"viewCount": "900000"},
                        },
                    ]
                },
            )
        if "google.serper.dev/search" in url:
            call_counts["serper"] += 1
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "Breaking Bad Scenepack Reel",
                            "link": "https://www.instagram.com/reel/C9ReelCode1/?igsh=tracking",
                            "snippet": "Breaking Bad 4K scenepack link in bio #breakingbadscenepack",
                        },
                        {
                            "title": "Tag Page Should Be Rejected",
                            "link": "https://www.instagram.com/explore/tags/breakingbadscenepack/",
                            "snippet": "Tag page",
                        },
                    ]
                },
            )
        return httpx.Response(404)

    settings = _build_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(settings, http_client=client)
        first = await service.search("Breaking Bad")
        second = await service.search("Breaking Bad")

    assert first.cached is False
    assert first.youtube.status == PlatformStatus.SUCCESS
    assert len(first.youtube.results) == 1
    assert first.youtube.results[0].video_id == "ytVid123456"
    assert first.youtube.results[0].duration_formatted == "3:15"

    assert first.instagram.status == PlatformStatus.SUCCESS
    assert len(first.instagram.results) == 1
    assert first.instagram.results[0].media_id == "C9ReelCode1"
    assert first.instagram.results[0].url == "https://www.instagram.com/reel/C9ReelCode1/"
    assert first.instagram.results[0].verification_status == "unverified_search_index"
    assert "Breaking Bad Scenepack Reel" in (first.instagram.results[0].caption or "")

    assert second.cached is True
    assert call_counts == {"yt_search": 1, "yt_videos": 1, "serper": 1}


@pytest.mark.asyncio
async def test_youtube_success_with_instagram_failure(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "googleapis.com/youtube/v3/search" in url:
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": {"videoId": "ytVid123456"},
                            "snippet": {
                                "title": "Mr. Robot Scenepack 1080p",
                                "description": "Raw clips for editing",
                                "channelTitle": "MrPacks",
                            },
                        }
                    ]
                },
            )
        if "googleapis.com/youtube/v3/videos" in url:
            return httpx.Response(200, json={"items": []})
        if "google.serper.dev/search" in url:
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(404)

    settings = _build_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(settings, http_client=client)
        res = await service.search("Mr. Robot")

    assert res.youtube.status == PlatformStatus.SUCCESS
    assert len(res.youtube.results) == 1
    assert res.instagram.status == PlatformStatus.RATE_LIMITED
    assert res.instagram.results == []
    assert len(res.instagram.manual_search_aids) > 0


@pytest.mark.asyncio
async def test_instagram_success_with_youtube_timeout(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "googleapis.com/youtube/v3/search" in url:
            raise httpx.ReadTimeout("simulated timeout", request=request)
        if "google.serper.dev/search" in url:
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "Interstellar Scenepack",
                            "link": "https://www.instagram.com/p/IntPost1234/",
                            "snippet": "Interstellar scenepack #interstellarscenepack",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    settings = _build_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(settings, http_client=client)
        res = await service.search("Interstellar")

    assert res.youtube.status == PlatformStatus.TIMEOUT
    assert res.instagram.status == PlatformStatus.SUCCESS
    assert len(res.instagram.results) == 1


@pytest.mark.asyncio
async def test_malformed_and_no_results_responses(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "googleapis.com/youtube/v3/search" in url:
            return httpx.Response(200, json={"items": []})
        if "google.serper.dev/search" in url:
            return httpx.Response(200, content=b"{not-valid-json")
        return httpx.Response(404)

    settings = _build_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        service = SearchService(settings, http_client=client)
        res = await service.search("XyzzyNonExistent999")

    assert res.youtube.status == PlatformStatus.NO_RESULTS
    assert res.instagram.status == PlatformStatus.PROVIDER_ERROR


def test_fastapi_missing_credentials_and_health_hides_secrets(tmp_path):
    settings = Settings(
        youtube_api_key="",
        serper_api_key="",
        tavily_api_key="",
        brave_api_key="",
        instagram_access_token="",
        instagram_business_account_id="",
        cache_db_path=str(tmp_path / "api_cache.db"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        health_json = health.json()
        assert health_json["status"] == "degraded"
        assert health_json["youtube"]["configured"] is False
        assert health_json["instagram"]["configured"] is False

        search = client.get("/api/search", params={"q": "Interstellar"})
        assert search.status_code == 200
        data = search.json()
        assert data["youtube"]["status"] == "missing_credentials"
        assert data["instagram"]["status"] == "missing_credentials"
        assert data["youtube"]["results"] == []
        assert data["instagram"]["results"] == []
        assert len(data["instagram"]["manual_search_aids"]) >= 1

        bad = client.get("/api/search", params={"q": "   "})
        assert bad.status_code == 400

        home = client.get("/")
        assert home.status_code == 200
        assert "SceneFinder" in home.text
