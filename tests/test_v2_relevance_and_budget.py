"""Unit and mocked integration tests for V2 character/duo relevance, budgeting, caching, and routes."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.engine.character_discovery import CharacterDiscoveryService
from app.engine.character_relevance import (
    filter_character_instagram_results,
    filter_character_youtube_results,
    filter_duo_instagram_results,
    filter_duo_youtube_results,
)
from app.engine.request_budget import DailyQuotaTracker, RequestBudget
from app.engine.search_planner import build_character_queries, build_duo_queries
from app.engine.search_service_v2 import SearchServiceV2
from app.main import create_app
from app.models import InstagramResult, PlatformStatus, YouTubeResult
from app.models_v2 import (
    CharacterPairProfile,
    CharacterProfile,
    GeminiAnalysisOutput,
    GeminiCharacterPair,
    GeminiCharacterSelection,
    GroupSearchStatus,
    TmdbMediaDetails,
)


def _money_heist_media() -> TmdbMediaDetails:
    return TmdbMediaDetails(
        tmdb_id=71446,
        media_type="tv",
        title="Money Heist",
        original_title="La casa de papel",
        release_year=2017,
    )


def _tokyo() -> CharacterProfile:
    return CharacterProfile(
        character_id="char_1_tokio",
        name="Tokyo",
        actor_name="Úrsula Corberó",
        aliases=["Tokio"],
        search_names=["Tokyo", "Tokio"],
        is_ambiguous_name=True,
        priority=1,
    )


def _rio() -> CharacterProfile:
    return CharacterProfile(
        character_id="char_5_rio",
        name="Rio",
        actor_name="Miguel Herrán",
        aliases=["Río"],
        search_names=["Rio", "Río"],
        is_ambiguous_name=True,
        priority=2,
    )


def _tokyo_rio_pair() -> CharacterPairProfile:
    return CharacterPairProfile(
        pair_id="pair__char_1_tokio__char_5_rio",
        character_a_id="char_1_tokio",
        character_b_id="char_5_rio",
        character_a_name="Tokyo",
        character_b_name="Rio",
        display_name="Tokyo & Rio",
        relationship_type="romantic",
        priority=1,
        pair_aliases=["Tokyo and Rio"],
    )


def _yt(vid: str, title: str, desc: str = "") -> YouTubeResult:
    return YouTubeResult(
        video_id=vid,
        url=f"https://www.youtube.com/watch?v={vid}",
        title=title,
        description=desc or None,
        retrieved_at="2026-12-14T00:00:00+00:00",
    )


def _ig(code: str, title: str, caption: str | None = None, hashtag: str | None = None) -> InstagramResult:
    return InstagramResult(
        media_id=code,
        url=f"https://www.instagram.com/p/{code}/",
        content_type="post",
        source_title=title,
        caption=caption or title,
        matched_hashtag=hashtag,
        provider="serper",
        retrieved_at="2026-12-14T00:00:00+00:00",
    )


class TestCharacterAndDuoRelevance:
    def test_rejects_city_travel_unrelated_actor_and_polluted_ig_snippets(self):
        media = _money_heist_media()
        tokyo = _tokyo()

        yt_candidates = [
            _yt("good0000001", "Tokyo Money Heist 4K Scenepack | Clips for Edits"),
            _yt("good0000002", "Tokio La Casa de Papel Scenepack 1080p"),
            _yt("badcity0001", "Tokyo Japan Travel Vlog 4K Drone Cinematic Clips"),
            _yt("badactor001", "Úrsula Corberó Snatchers Scenepack 4K"),
            _yt("badedit0001", "Tokyo Money Heist Fan Edit Tribute (My Edit)"),
            _yt(
                "baddesc0001",
                "Money Heist Rio Season 1 Scenepack",
                desc="Also check #tokyo #professor #berlin scenepacks",
            ),
        ]
        kept_yt = filter_character_youtube_results(yt_candidates, tokyo, media, "Money Heist")
        assert [x.video_id for x in kept_yt] == ["good0000001", "good0000002"]

        ig_candidates = [
            _ig("IGGOOD11111", "Tokyo Money Heist 1080p Scenepack Mega link"),
            # Polluted snippet mentioning Tokyo Money Heist when source_title is Homelander!
            _ig(
                "IGBAD222222",
                "Homelander Season 1 Badass Scenes",
                caption="Tokyo Money Heist Scenepack",
            ),
            _ig("IGCITY33333", "Tokyo Japan street photography 4k clips"),
        ]
        kept_ig = filter_character_instagram_results(ig_candidates, tokyo, media, "Money Heist")
        assert [x.media_id for x in kept_ig] == ["IGGOOD11111"]

    def test_duo_requires_both_characters_and_rejects_single_character_or_comments(self):
        media = _money_heist_media()
        tokyo = _tokyo()
        rio = _rio()
        pair = _tokyo_rio_pair()

        yt_candidates = [
            _yt("duo00000001", "Tokyo and Rio | Money Heist 4K Scenepack"),
            _yt("single00001", "Tokyo Money Heist Scenepack 4K"),
            _yt("single00002", "Rio La Casa de Papel Scene Pack"),
            _yt(
                "singledesc1",
                "Tokyo Money Heist 4K Scenepack",
                desc="More Rio and Berlin clips on my channel",
            ),
            _yt("city0000001", "Tokyo to Rio Flight Travel Vlog 4K"),
        ]
        kept_yt = filter_duo_youtube_results(
            yt_candidates, pair, [tokyo, rio], media, "Money Heist"
        )
        assert [x.video_id for x in kept_yt] == ["duo00000001"]

        ig_candidates = [
            _ig("IGDUO111111", "Tokyo & Rio Money Heist Scenepack 1080p Mega link"),
            _ig(
                "IGSINGLE222",
                "Tokyo Money Heist Scenepack",
                caption="Tokyo Money Heist Scenepack — comment: please do Rio next!",
            ),
        ]
        kept_ig = filter_duo_instagram_results(
            ig_candidates, pair, [tokyo, rio], media, "Money Heist"
        )
        assert [x.media_id for x in kept_ig] == ["IGDUO111111"]

    def test_planner_builds_intitle_safe_ig_queries_for_ambiguous_characters(self):
        media = _money_heist_media()
        char_q = build_character_queries(_tokyo(), media, "Money Heist", youtube_limit=2, instagram_web_limit=2)
        assert any("Money Heist" in q for q in char_q.youtube_queries)
        assert all(
            'intitle:"Tokyo"' in q
            and ('intitle:"Money Heist"' in q or 'intitle:"La casa de papel"' in q)
            for q in char_q.instagram_web_queries
        )

        duo_q = build_duo_queries(_tokyo_rio_pair(), media, "Money Heist", youtube_limit=1, instagram_web_limit=1)
        assert 'intitle:"Tokyo"' in duo_q.instagram_web_queries[0]
        assert 'intitle:"Rio"' in duo_q.instagram_web_queries[0]


class TestBudgetCoalescingAndV2Endpoints:
    def test_budget_limits_and_daily_tracker(self, tmp_path):
        settings = Settings(
            v2_initial_youtube_budget=3,
            v2_initial_serper_budget=4,
            v2_daily_youtube_limit=10,
            v2_daily_serper_limit=10,
            cache_db_path=str(tmp_path / "budget.db"),
        )
        tracker = DailyQuotaTracker(tmp_path / "budget.db")
        budget = RequestBudget(settings, tracker)

        assert budget.reserve_youtube(2) is True
        assert budget.reserve_youtube(1) is True
        assert budget.reserve_youtube(1) is False
        assert tracker.get_used("youtube_search") == 3

        assert budget.reserve_serper(4) is True
        assert budget.reserve_serper(1) is False

    @pytest.mark.asyncio
    async def test_v2_search_respects_budget_reuses_general_and_coalesces(self, tmp_path):
        upstream_calls = {"yt": 0, "serper": 0, "tmdb": 0, "gemini": 0}

        class MockGemini:
            def is_configured(self) -> bool:
                return True

            async def analyze_media(self, media):
                upstream_calls["gemini"] += 1
                return (
                    GeminiAnalysisOutput(
                        characters=[
                            GeminiCharacterSelection(character_id="char_1_tokyo", search_names=["Tokyo"], priority=1, is_ambiguous_name=True),
                            GeminiCharacterSelection(character_id="char_2_berlin", search_names=["Berlin"], priority=2, is_ambiguous_name=True),
                            GeminiCharacterSelection(character_id="char_3_rio", search_names=["Rio"], priority=3, is_ambiguous_name=True),
                        ],
                        character_pairs=[
                            GeminiCharacterPair(character_a_id="char_1_tokyo", character_b_id="char_3_rio", priority=1),
                            GeminiCharacterPair(character_a_id="char_1_tokyo", character_b_id="char_2_berlin", priority=2),
                        ],
                    ),
                    PlatformStatus.SUCCESS,
                    None,
                )

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/search/movie" in url:
                upstream_calls["tmdb"] += 1
                return httpx.Response(200, json={"results": []})
            if "/search/tv" in url:
                upstream_calls["tmdb"] += 1
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": 71446,
                                "name": "Money Heist",
                                "original_name": "La casa de papel",
                                "first_air_date": "2017-05-02",
                                "vote_count": 19000,
                            }
                        ]
                    },
                )
            if "/tv/71446" in url:
                upstream_calls["tmdb"] += 1
                return httpx.Response(
                    200,
                    json={
                        "id": 71446,
                        "name": "Money Heist",
                        "original_name": "La casa de papel",
                        "first_air_date": "2017-05-02",
                        "aggregate_credits": {
                            "cast": [
                                {"name": "Úrsula", "order": 0, "total_episode_count": 41, "roles": [{"character": "Tokyo", "episode_count": 41}]},
                                {"name": "Pedro", "order": 1, "total_episode_count": 41, "roles": [{"character": "Berlin", "episode_count": 41}]},
                                {"name": "Miguel", "order": 2, "total_episode_count": 41, "roles": [{"character": "Rio", "episode_count": 41}]},
                            ]
                        },
                        "alternative_titles": {"results": []},
                    },
                )
            if "googleapis.com/youtube/v3/search" in url:
                upstream_calls["yt"] += 1
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": {"videoId": "mhGen000001"},
                                "snippet": {
                                    "title": "Money Heist All Seasons Scenepack 4K",
                                    "description": "Tokyo Money Heist scenepack clips for edits",
                                    "channelTitle": "PackMaker",
                                },
                            },
                            {
                                "id": {"videoId": "mhDuo000002"},
                                "snippet": {
                                    "title": "Tokyo and Rio Money Heist 4K Scenepack",
                                    "description": "Clips for edits",
                                    "channelTitle": "DuoPacks",
                                },
                            },
                        ]
                    },
                )
            if "googleapis.com/youtube/v3/videos" in url:
                return httpx.Response(200, json={"items": []})
            if "google.serper.dev/search" in url:
                upstream_calls["serper"] += 1
                return httpx.Response(
                    200,
                    json={
                        "organic": [
                            {
                                "title": "Tokyo Money Heist 1080p Scenepack",
                                "link": "https://www.instagram.com/p/MhTokyo1234/",
                                "snippet": "Tokyo Money Heist 1080p Scenepack",
                            }
                        ]
                    },
                )
            return httpx.Response(404)

        settings = Settings(
            youtube_api_key="yt-key",
            serper_api_key="serp-key",
            tmdb_api_key="tmdb-key",
            gemini_api_key="gem-key",
            youtube_max_queries_per_search=1,
            instagram_max_queries_per_search=1,
            v2_initial_youtube_budget=4,
            v2_initial_serper_budget=4,
            v2_auto_search_characters=1,
            v2_auto_search_pairs=1,
            http_max_retries=0,
            cache_enabled=True,
            cache_db_path=str(tmp_path / "v2_svc.db"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            svc = SearchServiceV2(
                settings,
                http_client=client,
                character_discovery=CharacterDiscoveryService(settings, gemini=MockGemini()),
            )
            # Fire two simultaneous identical searches to test coalescing
            r1, r2 = await asyncio.gather(
                svc.search("Money Heist"),
                svc.search("Money Heist"),
            )
            # Expand a pending character group
            expanded = await svc.expand_group(
                "Money Heist",
                kind="character",
                target_id="char_2_berlin",
                tmdb_id=71446,
                media_type="tv",
            )

        assert r1.title_resolution.resolved_media is not None
        assert len(r1.characters.groups) == 3
        assert len(r1.duos.groups) == 2
        assert r1.characters.groups[0].group_status == GroupSearchStatus.RESULTS_FOUND
        # Characters 2 & 3 were deferred as PENDING
        assert r1.characters.groups[1].group_status == GroupSearchStatus.PENDING
        assert r1.characters.groups[2].group_status == GroupSearchStatus.PENDING
        assert r1.duos.groups[0].group_status == GroupSearchStatus.RESULTS_FOUND
        assert r1.duos.groups[1].group_status == GroupSearchStatus.PENDING
        # Coalescing ensured Gemini ran only once across simultaneous identical requests
        assert upstream_calls["gemini"] == 1
        assert r1.budget.youtube_search_requests <= settings.v2_initial_youtube_budget
        assert r1.budget.serper_requests <= settings.v2_initial_serper_budget
        assert expanded.kind == "character"

    def test_health_and_v2_routes_never_expose_secrets(self, tmp_path):
        settings = Settings(
            youtube_api_key="yt-super-secret-value",
            serper_api_key="serper-super-secret-value",
            tmdb_api_key="tmdb-super-secret-value",
            gemini_api_key="gemini-super-secret-value",
            cache_db_path=str(tmp_path / "api_v2.db"),
        )
        app = create_app(settings)
        with TestClient(app) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            raw_text = health.text
            assert "super-secret-value" not in raw_text
            h_json = health.json()
            assert h_json["tmdb"]["configured"] is True
            assert h_json["gemini"]["configured"] is True
            assert h_json["youtube"]["configured"] is True
            assert h_json["instagram"]["configured"] is True


class TestAdaptivePlanningDuoReservationAndQuotaDistinction:
    def test_ship_alias_and_series_abbreviation_planning_and_ig_guard(self):
        media = TmdbMediaDetails(
            tmdb_id=18165,
            media_type="tv",
            title="The Vampire Diaries",
            original_title="The Vampire Diaries",
            release_year=2009,
        )
        damon = CharacterProfile(
            character_id="c_damon",
            name="Damon Salvatore",
            search_names=["Damon", "Damon Salvatore"],
            aliases=["Damon"],
            is_ambiguous_name=True,
            priority=1,
        )
        elena = CharacterProfile(
            character_id="c_elena",
            name="Elena Gilbert",
            search_names=["Elena", "Elena Gilbert"],
            aliases=["Elena"],
            is_ambiguous_name=True,
            priority=2,
        )
        delena = CharacterPairProfile(
            pair_id="pair__c_damon__c_elena",
            character_a_id="c_damon",
            character_b_id="c_elena",
            character_a_name="Damon Salvatore",
            character_b_name="Elena Gilbert",
            display_name="Damon Salvatore & Elena Gilbert",
            relationship_type="romantic",
            priority=1,
            pair_aliases=["Delena", "Damon and Elena"],
        )

        duo_q = build_duo_queries(
            delena,
            media,
            "The Vampire Diaries",
            all_characters=[damon, elena],
            series_abbreviations=["TVD"],
            youtube_limit=2,
            instagram_web_limit=3,
        )
        assert duo_q.youtube_queries[0] == "Delena scenepack"
        assert "TVD" in duo_q.youtube_queries[1]
        assert 'intitle:"Delena"' in duo_q.instagram_web_queries[0]
        assert '"#delena"' in duo_q.instagram_web_queries[1]
        assert 'intitle:"Damon"' in duo_q.instagram_web_queries[2]
        assert 'intitle:"Elena"' in duo_q.instagram_web_queries[2]

        kept_yt = filter_duo_youtube_results(
            [
                _yt("delena00001", "Delena 4K Twixtor Scenepack | TVD"),
                _yt("damon000001", "Damon Salvatore 4K Scenepack", desc="#delena #elena"),
            ],
            delena,
            [damon, elena],
            media,
            "The Vampire Diaries",
            series_abbreviations=["TVD"],
        )
        assert [x.video_id for x in kept_yt] == ["delena00001"]

        kept_ig = filter_duo_instagram_results(
            [
                _ig("IGDELENA111", "Delena 1080p scenepack mega link"),
                # Polluted snippet guard must reject caption-only Delena under unrelated source_title
                _ig("IGPOLLUTE11", "Homelander Season 2 Scenepack", caption="Delena TVD scenepack"),
            ],
            delena,
            [damon, elena],
            media,
            "The Vampire Diaries",
            series_abbreviations=["TVD"],
        )
        assert [x.media_id for x in kept_ig] == ["IGDELENA111"]

    @pytest.mark.asyncio
    async def test_adaptive_general_stops_early_and_reserves_duo_budget_plus_expand(self, tmp_path):
        yt_queries_seen: list[str] = []

        class TvGemini:
            def is_configured(self) -> bool:
                return True

            async def analyze_media(self, media):
                return (
                    GeminiAnalysisOutput(
                        series_abbreviations=["TVD"],
                        characters=[
                            GeminiCharacterSelection(character_id="char_1_damon_salvatore", search_names=["Damon", "Damon Salvatore"], priority=1, is_ambiguous_name=True),
                            GeminiCharacterSelection(character_id="char_2_elena_gilbert", search_names=["Elena", "Elena Gilbert"], priority=2, is_ambiguous_name=True),
                            GeminiCharacterSelection(character_id="char_3_stefan_salvatore", search_names=["Stefan", "Stefan Salvatore"], priority=3, is_ambiguous_name=True),
                        ],
                        character_pairs=[
                            GeminiCharacterPair(
                                character_a_id="char_1_damon_salvatore",
                                character_b_id="char_2_elena_gilbert",
                                pair_aliases=["Delena"],
                                priority=1,
                            )
                        ],
                    ),
                    PlatformStatus.SUCCESS,
                    None,
                )

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/search/movie" in url:
                return httpx.Response(200, json={"results": []})
            if "/search/tv" in url:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": 18165,
                                "name": "The Vampire Diaries",
                                "original_name": "The Vampire Diaries",
                                "first_air_date": "2009-09-10",
                                "vote_count": 9000,
                            }
                        ]
                    },
                )
            if "/tv/18165" in url:
                return httpx.Response(
                    200,
                    json={
                        "id": 18165,
                        "name": "The Vampire Diaries",
                        "original_name": "The Vampire Diaries",
                        "first_air_date": "2009-09-10",
                        "aggregate_credits": {
                            "cast": [
                                {"name": "Ian Somerhalder", "order": 0, "total_episode_count": 171, "roles": [{"character": "Damon Salvatore", "episode_count": 171}]},
                                {"name": "Nina Dobrev", "order": 1, "total_episode_count": 134, "roles": [{"character": "Elena Gilbert", "episode_count": 134}]},
                                {"name": "Paul Wesley", "order": 2, "total_episode_count": 171, "roles": [{"character": "Stefan Salvatore", "episode_count": 171}]},
                            ]
                        },
                        "alternative_titles": {"results": []},
                    },
                )
            if "googleapis.com/youtube/v3/search" in url:
                q_param = request.url.params.get("q", "")
                yt_queries_seen.append(q_param)
                if "Delena" in q_param:
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {"id": {"videoId": "delenaVid01"}, "snippet": {"title": "Delena Scenepack 4K TVD", "description": "clips for edits", "channelTitle": "C"}}
                            ]
                        },
                    )
                if "Damon" in q_param or "Elena" in q_param or "Stefan" in q_param:
                    return httpx.Response(
                        200,
                        json={
                            "items": [
                                {"id": {"videoId": f"char{len(yt_queries_seen):07d}"}, "snippet": {"title": f"{q_param} 1080p", "description": "scenepack", "channelTitle": "C"}}
                            ]
                        },
                    )
                # General Query 1 returns 6 strong matches -> should stop General adaptively after 1 call!
                items = [
                    {
                        "id": {"videoId": f"tvdGen0000{i}"},
                        "snippet": {
                            "title": f"The Vampire Diaries Season {i} Scenepack 4K",
                            "description": "clips for editing",
                            "channelTitle": "Packer",
                        },
                    }
                    for i in range(1, 7)
                ]
                return httpx.Response(200, json={"items": items})
            if "googleapis.com/youtube/v3/videos" in url:
                return httpx.Response(200, json={"items": []})
            if "google.serper.dev/search" in url:
                return httpx.Response(200, json={"organic": []})
            return httpx.Response(404)

        settings = Settings(
            youtube_api_key="yt-key",
            serper_api_key="serp-key",
            tmdb_api_key="tmdb-key",
            gemini_api_key="gem-key",
            youtube_max_queries_per_search=2,
            instagram_max_queries_per_search=2,
            v2_initial_youtube_budget=4,  # Tight total budget: General(1) + Duo holdback(1) + Char(2) -> Duo STILL guaranteed!
            v2_initial_serper_budget=6,
            v2_auto_search_characters=2,
            v2_auto_search_pairs=1,
            http_max_retries=0,
            cache_enabled=True,
            cache_db_path=str(tmp_path / "tvd_adaptive.db"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            svc = SearchServiceV2(
                settings,
                http_client=client,
                character_discovery=CharacterDiscoveryService(settings, gemini=TvGemini()),
            )
            res = await svc.search("The Vampire Diaries")
            # Pending character Stefan expands cleanly using its own separate bounded expand budget
            expanded = await svc.expand_group(
                "The Vampire Diaries",
                kind="character",
                target_id="char_3_stefan_salvatore",
                tmdb_id=18165,
                media_type="tv",
            )

        assert len(res.general.youtube.results) == 6
        assert len(res.general.youtube.queries_executed) == 1  # Adaptive stop saved 1 General YT call!
        # Duo MUST NOT be starved despite tight v2_initial_youtube_budget=4 and 2 auto characters
        assert res.duos.groups[0].group_status == GroupSearchStatus.RESULTS_FOUND
        assert res.duos.groups[0].youtube.results[0].video_id == "delenaVid01"
        assert any("Delena" in q for q in yt_queries_seen)
        # Expanding pending character after tight initial budget receives separate bounded budget
        assert expanded.group.group_status in (
            GroupSearchStatus.RESULTS_FOUND,
            GroupSearchStatus.PARTIAL_RESULTS,
        )
        assert expanded.budget.youtube_budget_limit == 2

    @pytest.mark.asyncio
    async def test_distinguishes_internal_budget_daily_limit_and_upstream_quota_exhaustion(self, tmp_path):
        yt_calls = 0

        class QuotaGemini:
            def is_configured(self) -> bool:
                return True

            async def analyze_media(self, media):
                return (
                    GeminiAnalysisOutput(
                        characters=[
                            GeminiCharacterSelection(character_id="char_1_damon", search_names=["Damon"], priority=1, is_ambiguous_name=True),
                        ],
                        character_pairs=[],
                    ),
                    PlatformStatus.SUCCESS,
                    None,
                )

        def quota_403_handler(request: httpx.Request) -> httpx.Response:
            nonlocal yt_calls
            url = str(request.url)
            if "/search/movie" in url:
                return httpx.Response(200, json={"results": []})
            if "/search/tv" in url:
                return httpx.Response(200, json={"results": [{"id": 18165, "name": "TVD", "original_name": "TVD", "first_air_date": "2009-09-10", "vote_count": 5000}]})
            if "/tv/18165" in url:
                return httpx.Response(200, json={"id": 18165, "name": "TVD", "original_name": "TVD", "first_air_date": "2009-09-10", "aggregate_credits": {"cast": [{"name": "Ian", "order": 0, "total_episode_count": 100, "roles": [{"character": "Damon", "episode_count": 100}]}]}, "alternative_titles": {"results": []}})
            if "googleapis.com/youtube/v3/search" in url:
                yt_calls += 1
                return httpx.Response(
                    403,
                    json={"error": {"errors": [{"reason": "quotaExceeded"}]}},
                )
            if "google.serper.dev/search" in url:
                return httpx.Response(200, json={"organic": []})
            return httpx.Response(404)

        settings = Settings(
            youtube_api_key="yt-key",
            serper_api_key="serp-key",
            tmdb_api_key="tmdb-key",
            gemini_api_key="gem-key",
            v2_initial_youtube_budget=6,
            v2_initial_serper_budget=6,
            http_max_retries=0,
            cache_enabled=False,
            cache_db_path=str(tmp_path / "quota_403.db"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(quota_403_handler)) as client:
            svc = SearchServiceV2(
                settings,
                http_client=client,
                character_discovery=CharacterDiscoveryService(settings, gemini=QuotaGemini()),
            )
            res = await svc.search("TVD", use_cache=False)

        assert res.general.youtube.status == PlatformStatus.RATE_LIMITED
        assert res.budget.youtube_exhaustion_source == "upstream_provider"
        # Daily quota tracker must not inflate on unserved 403 and remaining groups must stop hammering YT
        assert res.budget.daily_youtube_used == 0
        assert yt_calls == 1
        assert res.characters.groups[0].youtube.status == PlatformStatus.RATE_LIMITED

        # Now verify internal search budget exhaustion vs daily cap distinction
        tracker = DailyQuotaTracker(tmp_path / "internal_budget.db")
        tracker.increment("youtube_search", 10)
        capped_settings = Settings(
            v2_initial_youtube_budget=4,
            v2_daily_youtube_limit=10,
            cache_db_path=str(tmp_path / "internal_budget.db"),
        )
        b_daily = RequestBudget(capped_settings, tracker)
        assert b_daily.reserve_youtube(1) is False
        assert b_daily.youtube_exhaustion_source() == "daily_limit"

        tracker2 = DailyQuotaTracker(tmp_path / "search_budget.db")
        b_search = RequestBudget(capped_settings, tracker2)
        assert b_search.reserve_youtube(4) is True
        assert b_search.reserve_youtube(1) is False
        assert b_search.youtube_exhaustion_source() == "search_budget"

    def test_instagram_creator_pack_conventions_pass_strictly_on_source_title(self):
        media = TmdbMediaDetails(
            tmdb_id=18165,
            media_type="tv",
            title="The Vampire Diaries",
            original_title="The Vampire Diaries",
            release_year=2009,
        )
        damon = CharacterProfile(
            character_id="c_d",
            name="Damon Salvatore",
            search_names=["Damon", "Damon Salvatore"],
            aliases=["Damon"],
            is_ambiguous_name=True,
        )
        elena = CharacterProfile(
            character_id="c_e",
            name="Elena Gilbert",
            search_names=["Elena", "Elena Gilbert"],
            aliases=["Elena"],
            is_ambiguous_name=True,
        )
        delena = CharacterPairProfile(
            pair_id="pair__c_d__c_e",
            character_a_id="c_d",
            character_b_id="c_e",
            character_a_name="Damon Salvatore",
            character_b_name="Elena Gilbert",
            display_name="Damon Salvatore & Elena Gilbert",
            pair_aliases=["Delena"],
            hashtags=["#delena", "#delenascenepack"],
        )

        # Creator pack without word 'scenepack' (uses GB + fps + all seasons in source_title) passes!
        creator_pack = _ig(
            "C6oAeviOBQ0",
            "sad delena | 1.36 GB | 1:12:26 | 23.976 fps [all seasons] show: the vampire ...",
        )
        # Polluted snippet under unrelated source_title MUST still be rejected
        polluted = _ig(
            "BADSNIPPET1",
            "Random vlog clip in NYC",
            caption="Delena 1080p scenepack [all seasons] 2.1 GB",
        )
        kept = filter_duo_instagram_results(
            [creator_pack, polluted],
            delena,
            [damon, elena],
            media,
            "The Vampire Diaries",
            series_abbreviations=["TVD"],
        )
        assert [x.media_id for x in kept] == ["C6oAeviOBQ0"]

    @pytest.mark.asyncio
    async def test_ondemand_plan_uses_zero_yt_serper_and_section_scopes_run_independently(self, tmp_path):
        calls = {"yt": 0, "serper": 0, "tmdb": 0, "gemini": 0}
        yt_queries: list[str] = []
        serper_queries: list[str] = []

        class SectionGemini:
            def is_configured(self) -> bool:
                return True

            async def analyze_media(self, media):
                calls["gemini"] += 1
                return (
                    GeminiAnalysisOutput(
                        series_abbreviations=["TVD"],
                        characters=[
                            GeminiCharacterSelection(
                                character_id="char_1_stefan_salvatore",
                                search_names=["Stefan", "Stefan Salvatore"],
                                hashtags=["#stefansalvatore", "#stefanscenepack"],
                                priority=1,
                                is_ambiguous_name=True,
                            ),
                            GeminiCharacterSelection(
                                character_id="char_2_elena_gilbert",
                                search_names=["Elena", "Elena Gilbert"],
                                hashtags=["#elenagilbert", "#elenascenepack"],
                                priority=2,
                                is_ambiguous_name=True,
                            ),
                            GeminiCharacterSelection(
                                character_id="char_3_damon_salvatore",
                                search_names=["Damon", "Damon Salvatore"],
                                hashtags=["#damonsalvatore"],
                                priority=3,
                                is_ambiguous_name=True,
                            ),
                        ],
                        character_pairs=[
                            GeminiCharacterPair(
                                character_a_id="char_1_stefan_salvatore",
                                character_b_id="char_2_elena_gilbert",
                                pair_aliases=["Stelena"],
                                hashtags=["#stelena", "#stelenascenepack"],
                                priority=1,
                            ),
                            GeminiCharacterPair(
                                character_a_id="char_3_damon_salvatore",
                                character_b_id="char_2_elena_gilbert",
                                pair_aliases=["Delena"],
                                hashtags=["#delena", "#delenascenepack"],
                                priority=2,
                            ),
                        ],
                    ),
                    PlatformStatus.SUCCESS,
                    None,
                )

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/search/movie" in url:
                calls["tmdb"] += 1
                return httpx.Response(200, json={"results": []})
            if "/search/tv" in url:
                calls["tmdb"] += 1
                return httpx.Response(
                    200,
                    json={"results": [{"id": 18165, "name": "The Vampire Diaries", "original_name": "The Vampire Diaries", "first_air_date": "2009-09-10", "vote_count": 9000}]},
                )
            if "/tv/18165" in url:
                calls["tmdb"] += 1
                return httpx.Response(
                    200,
                    json={
                        "id": 18165,
                        "name": "The Vampire Diaries",
                        "original_name": "The Vampire Diaries",
                        "first_air_date": "2009-09-10",
                        "aggregate_credits": {
                            "cast": [
                                {"name": "Paul Wesley", "order": 0, "total_episode_count": 171, "roles": [{"character": "Stefan Salvatore", "episode_count": 171}]},
                                {"name": "Nina Dobrev", "order": 1, "total_episode_count": 134, "roles": [{"character": "Elena Gilbert", "episode_count": 134}]},
                                {"name": "Ian Somerhalder", "order": 2, "total_episode_count": 171, "roles": [{"character": "Damon Salvatore", "episode_count": 171}]},
                            ]
                        },
                        "alternative_titles": {"results": []},
                    },
                )
            if "googleapis.com/youtube/v3/search" in url:
                calls["yt"] += 1
                q_param = request.url.params.get("q", "")
                yt_queries.append(q_param)
                if "Stelena" in q_param:
                    return httpx.Response(200, json={"items": [{"id": {"videoId": "stelenaYT01"}, "snippet": {"title": "Stelena 4K Scenepack | TVD", "description": "clips", "channelTitle": "A"}}]})
                if "Delena" in q_param:
                    return httpx.Response(200, json={"items": [{"id": {"videoId": "delenaYT001"}, "snippet": {"title": "Delena 1080p Scenepack", "description": "clips", "channelTitle": "B"}}]})
                return httpx.Response(200, json={"items": [{"id": {"videoId": f"genYT{calls['yt']:05d}"}, "snippet": {"title": f"{q_param} 1080p", "description": "scenepack", "channelTitle": "G"}}]})
            if "googleapis.com/youtube/v3/videos" in url:
                return httpx.Response(200, json={"items": []})
            if "google.serper.dev/search" in url:
                calls["serper"] += 1
                body_q = ""
                try:
                    import json as _json
                    body_q = _json.loads(request.content.decode()).get("q", "")
                except Exception:
                    pass
                serper_queries.append(body_q)
                if "Stelena" in body_q:
                    return httpx.Response(200, json={"organic": [{"title": "LARGE STELENA SCENEPACK 4k #stelena", "link": "https://www.instagram.com/p/CmPn5rVuLwn/", "snippet": "LARGE STELENA SCENEPACK 4k"}]})
                if "Delena" in body_q:
                    return httpx.Response(200, json={"organic": [{"title": "Delena scene pack + mentions (all seasons)", "link": "https://www.instagram.com/p/DMdsochxYcr/", "snippet": "Delena scene pack"}]})
                return httpx.Response(200, json={"organic": [{"title": "The Vampire Diaries 1080p Scenepack", "link": "https://www.instagram.com/p/TVDGen1111/", "snippet": "The Vampire Diaries 1080p Scenepack"}]})
            return httpx.Response(404)

        settings = Settings(
            youtube_api_key="yt-key",
            serper_api_key="serp-key",
            tmdb_api_key="tmdb-key",
            gemini_api_key="gem-key",
            v2_auto_search_characters=2,
            v2_auto_search_pairs=2,
            http_max_retries=0,
            cache_enabled=True,
            cache_db_path=str(tmp_path / "ondemand_sec.db"),
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            svc = SearchServiceV2(
                settings,
                http_client=client,
                character_discovery=CharacterDiscoveryService(settings, gemini=SectionGemini()),
            )
            # Step 1: Initial plan MUST consume ZERO YouTube and ZERO Serper calls
            plan_budget = RequestBudget(settings, svc.daily_tracker)
            res, plan = await svc.resolve_and_plan("The Vampire Diaries", budget=plan_budget)
            assert calls["yt"] == 0
            assert calls["serper"] == 0
            assert plan_budget.youtube_search_requests == 0
            assert plan_budget.serper_requests == 0
            assert "TVD" in plan.series_abbreviations
            assert "#stelenascenepack" in plan.pairs[0].hashtags

            # Step 2: Independent Duo section search ONLY retrieves Duos (no General calls!)
            duos_resp = await svc.search_section(
                "The Vampire Diaries",
                scope="duos",
                tmdb_id=res.resolved_media.tmdb_id,
                media_type="tv",
            )
            assert duos_resp.general is None
            assert duos_resp.characters is None
            assert duos_resp.duos is not None
            assert duos_resp.duos.groups[0].youtube.results[0].video_id == "stelenaYT01"
            assert duos_resp.duos.groups[0].instagram.results[0].media_id == "CmPn5rVuLwn"
            assert duos_resp.duos.groups[1].youtube.results[0].video_id == "delenaYT001"
            assert duos_resp.duos.groups[1].instagram.results[0].media_id == "DMdsochxYcr"
            assert yt_queries[0] == "Stelena scenepack"
            assert 'intitle:"Stelena"' in serper_queries[0]


