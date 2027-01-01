"""Live integration tests for SceneFinder V2 (TMDB, Gemini, and 3-section retrieval)."""

import pytest

from app.config import get_settings
from app.engine.character_discovery import CharacterDiscoveryService
from app.engine.search_service_v2 import SearchServiceV2
from app.models import PlatformStatus
from app.models_v2 import GroupSearchStatus


def _v2_keys_ready() -> bool:
    s = get_settings()
    return (
        s.youtube_configured
        and s.serper_configured
        and s.tmdb_configured
        and s.gemini_configured
    )


def _core_v2_keys_ready() -> bool:
    s = get_settings()
    return s.youtube_configured and s.serper_configured and s.tmdb_configured


@pytest.mark.asyncio
@pytest.mark.skipif(not _v2_keys_ready(), reason="All 4 V2 API keys required for live V2 test")
async def test_live_v2_money_heist_three_section_discovery():
    settings = get_settings()
    async with SearchServiceV2(settings) as service:
        res = await service.search(
            "Money Heist",
            use_cache=False,
            auto_characters=2,
            auto_pairs=1,
        )
        assert res.title_resolution.status == "resolved"
        assert res.title_resolution.resolved_media is not None
        assert res.title_resolution.resolved_media.tmdb_id == 71446
        if res.intelligence.analysis_source == "tmdb_gemini":
            assert len(res.characters.groups) >= 6
            assert len(res.duos.groups) >= 3
        else:
            # Graceful fallback when Gemini returns transient 503/504
            assert res.intelligence.analysis_source == "tmdb_fallback"
            assert len(res.characters.groups) >= 6
            assert res.duos.groups == []
        assert len(res.general.youtube.results) > 0
        assert res.budget.youtube_search_requests <= settings.v2_initial_youtube_budget
        assert res.budget.serper_requests <= settings.v2_initial_serper_budget
        assert any(
            g.group_status == GroupSearchStatus.PENDING for g in res.characters.groups
        )


@pytest.mark.asyncio
@pytest.mark.skipif(not _core_v2_keys_ready(), reason="TMDB, YouTube, and Serper keys required")
async def test_live_v2_general_and_character_independent_of_gemini(tmp_path):
    """Verify General and TMDB-based Character discovery work live even when Gemini returns 503."""
    settings = get_settings().model_copy(update={"cache_db_path": str(tmp_path / "indep.db")})

    class Unavailable503Gemini:
        def is_configured(self) -> bool:
            return True

        async def analyze_media(self, media):
            return None, PlatformStatus.PROVIDER_ERROR, "Gemini API error (simulated 503)"

        def close(self) -> None:
            pass

    async with SearchServiceV2(
        settings,
        character_discovery=CharacterDiscoveryService(settings, gemini=Unavailable503Gemini()),
    ) as service:
        res = await service.search(
            "Breaking Bad",
            use_cache=False,
            auto_characters=2,
            auto_pairs=1,
        )
        assert res.title_resolution.status == "resolved"
        assert res.title_resolution.resolved_media is not None
        assert res.title_resolution.resolved_media.tmdb_id == 1396
        assert res.intelligence.analysis_source == "tmdb_fallback"
        assert len(res.general.youtube.results) > 0
        assert len(res.general.instagram.results) > 0
        assert len(res.characters.groups) >= 6
        assert any(
            g.group_status == GroupSearchStatus.RESULTS_FOUND and len(g.youtube.results) > 0
            for g in res.characters.groups[:2]
        )
        assert res.duos.groups == []
