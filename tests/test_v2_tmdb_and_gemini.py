"""Unit and mocked integration tests for TMDB resolution and Gemini character/duo discovery."""

import asyncio

import httpx
import pytest
from google.genai import errors as genai_errors

from app.config import Settings
from app.engine.character_discovery import (
    CharacterDiscoveryService,
    validate_gemini_analysis,
)
from app.engine.search_service_v2 import SearchServiceV2
from app.engine.title_resolver import TitleResolver, parse_title_query_hints
from app.models import PlatformStatus
from app.models_v2 import (
    GeminiAnalysisOutput,
    GeminiCharacterPair,
    GeminiCharacterSelection,
    TmdbCharacter,
    TmdbMediaDetails,
)
from app.providers.gemini import GeminiProvider
from app.providers.tmdb import TmdbProvider, _clean_character_name


def _v2_settings(tmp_path, **overrides) -> Settings:
    defaults = {
        "tmdb_api_key": "fake-tmdb-key",
        "gemini_api_key": "fake-gemini-key",
        "youtube_api_key": "",
        "serper_api_key": "",
        "http_max_retries": 0,
        "cache_enabled": True,
        "cache_db_path": str(tmp_path / "v2_test_cache.db"),
    }
    defaults.update(overrides)
    return Settings(**defaults)


class TestTmdbParsingAndResolution:
    def test_query_hint_parsing_and_character_cleanup(self):
        assert parse_title_query_hints("Money Heist Season 1") == ("Money Heist", None)
        assert parse_title_query_hints("Interstellar (2014)") == ("Interstellar", 2014)
        assert parse_title_query_hints("Animal 2023") == ("Animal", 2023)

        primary, aliases = _clean_character_name("Sergio 'The Professor' Marquina / Salva (voice)")
        assert "Sergio" in primary
        assert "The Professor" in aliases
        assert "Salva" in aliases

    @pytest.mark.asyncio
    async def test_tmdb_tv_aggregate_credits_and_duplicate_role_handling(self, tmp_path):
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
                                "id": 71446,
                                "name": "Money Heist",
                                "original_name": "La casa de papel",
                                "first_air_date": "2017-05-02",
                                "vote_count": 19000,
                                "popularity": 95.0,
                            }
                        ]
                    },
                )
            if "/tv/71446" in url:
                return httpx.Response(
                    200,
                    json={
                        "id": 71446,
                        "name": "Money Heist",
                        "original_name": "La casa de papel",
                        "first_air_date": "2017-05-02",
                        "number_of_seasons": 5,
                        "overview": "A criminal mastermind plans the biggest heist.",
                        "alternative_titles": {
                            "results": [
                                {"iso_3166_1": "US", "title": "Money Heist"},
                                {"iso_3166_1": "FR", "title": "La Maison de Papier"},
                            ]
                        },
                        "aggregate_credits": {
                            "cast": [
                                {
                                    "name": "Úrsula Corberó",
                                    "order": 0,
                                    "total_episode_count": 41,
                                    "roles": [{"character": "Tokio", "episode_count": 41}],
                                },
                                {
                                    "name": "Álvaro Morte",
                                    "order": 2,
                                    "total_episode_count": 41,
                                    "roles": [
                                        {"character": "Profesor", "episode_count": 41},
                                        {"character": "Guard #1", "episode_count": 1},
                                    ],
                                },
                            ]
                        },
                    },
                )
            return httpx.Response(404)

        settings = _v2_settings(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            resolver = TitleResolver(settings, TmdbProvider(settings))
            res = await resolver.resolve(client, "La Casa de Papel")

        assert res.status == "resolved"
        assert res.resolved_media is not None
        assert res.resolved_media.tmdb_id == 71446
        assert res.resolved_media.media_type == "tv"
        names = [c.name for c in res.resolved_media.characters]
        assert "Tokio" in names
        assert "Profesor" in names
        assert "Guard #1" not in names  # Generic role removed

    @pytest.mark.asyncio
    async def test_tmdb_ambiguous_title_and_unknown_title(self, tmp_path):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/search/movie" in url and "Animal" in url:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "id": 781732,
                                "title": "Animal",
                                "release_date": "2023-12-01",
                                "vote_count": 230,
                                "popularity": 40.0,
                            },
                            {
                                "id": 8767,
                                "title": "Animal",
                                "release_date": "1977-10-05",
                                "vote_count": 140,
                                "popularity": 15.0,
                            },
                        ]
                    },
                )
            if "/movie/781732" in url:
                return httpx.Response(
                    200,
                    json={
                        "id": 781732,
                        "title": "Animal",
                        "release_date": "2023-12-01",
                        "credits": {"cast": [{"name": "Ranbir Kapoor", "character": "Ranvijay", "order": 0}]},
                        "alternative_titles": {"titles": []},
                    },
                )
            return httpx.Response(200, json={"results": []})

        settings = _v2_settings(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            resolver = TitleResolver(settings, TmdbProvider(settings))
            ambig = await resolver.resolve(client, "Animal")
            unknown = await resolver.resolve(client, "XyzzyNonExistentFilm999")

        assert ambig.status == "ambiguous"
        assert len(ambig.candidates) >= 2
        assert unknown.status == "not_found"
        assert unknown.resolved_media is None

    @pytest.mark.asyncio
    async def test_tmdb_missing_credentials_handled_cleanly(self, tmp_path):
        settings = _v2_settings(tmp_path, tmdb_api_key="")
        async with httpx.AsyncClient() as client:
            res = await TitleResolver(settings).resolve(client, "Money Heist")
        assert res.status == "missing_credentials"
        assert res.resolved_media is None


class TestGeminiValidationAndFallback:
    def _sample_media(self) -> TmdbMediaDetails:
        return TmdbMediaDetails(
            tmdb_id=71446,
            media_type="tv",
            title="Money Heist",
            original_title="La casa de papel",
            release_year=2017,
            characters=[
                TmdbCharacter(character_id="c1", name="Tokio", actor_name="Úrsula Corberó", cast_order=0),
                TmdbCharacter(character_id="c2", name="Río", actor_name="Miguel Herrán", cast_order=1),
                TmdbCharacter(character_id="c3", name="Profesor", actor_name="Álvaro Morte", cast_order=2),
            ],
        )

    def test_rejects_unknown_ids_duplicates_self_pairs_and_unsafe_aliases(self, tmp_path):
        settings = _v2_settings(tmp_path)
        media = self._sample_media()
        raw = GeminiAnalysisOutput(
            characters=[
                GeminiCharacterSelection(
                    character_id="c1",
                    search_names=["Tokyo", "http://evil.com"],
                    aliases=["Tokio", "Money Heist"],
                    priority=1,
                ),
                GeminiCharacterSelection(character_id="c1", search_names=["Duplicate"], priority=2),
                GeminiCharacterSelection(character_id="unknown_999", search_names=["Fake"], priority=3),
                GeminiCharacterSelection(character_id="c2", search_names=["Rio"], priority=4),
            ],
            character_pairs=[
                GeminiCharacterPair(character_a_id="c1", character_b_id="c1", priority=1),  # self pair
                GeminiCharacterPair(character_a_id="c1", character_b_id="unknown_999", priority=2),
                GeminiCharacterPair(character_a_id="c2", character_b_id="c1", priority=3),
                GeminiCharacterPair(character_a_id="c1", character_b_id="c2", priority=4),  # reversed dup
            ],
        )

        chars, pairs, warnings = validate_gemini_analysis(media, raw, settings)
        assert [c.character_id for c in chars] == ["c1", "c2"]
        assert "http://evil.com" not in chars[0].search_names
        assert "Money Heist" not in chars[0].aliases
        assert len(pairs) == 1
        assert pairs[0].pair_id == "pair__c1__c2"
        assert len(warnings) >= 2

    @pytest.mark.asyncio
    async def test_gemini_failure_falls_back_to_tmdb_without_inventing_pairs(self, tmp_path):
        class BrokenGemini:
            def is_configured(self) -> bool:
                return True

            async def analyze_media(self, media):
                return None, PlatformStatus.RATE_LIMITED, "429 quota exceeded"

        settings = _v2_settings(tmp_path)
        service = CharacterDiscoveryService(settings, gemini=BrokenGemini())
        plan = await service.build_plan(self._sample_media())

        assert plan.analysis_source == "tmdb_fallback"
        assert plan.gemini_status == "rate_limited"
        assert len(plan.characters) == 3
        assert plan.pairs == []

    @pytest.mark.asyncio
    async def test_gemini_analysis_cache_reused_across_searches(self, tmp_path):
        call_counts = {"gemini": 0}

        class CountingGemini:
            def is_configured(self) -> bool:
                return True

            async def analyze_media(self, media):
                call_counts["gemini"] += 1
                return (
                    GeminiAnalysisOutput(
                        characters=[
                            GeminiCharacterSelection(character_id="char_1_tokio", search_names=["Tokyo"], priority=1),
                            GeminiCharacterSelection(character_id="char_2_rio", search_names=["Rio"], priority=2),
                        ],
                        character_pairs=[
                            GeminiCharacterPair(character_a_id="char_1_tokio", character_b_id="char_2_rio", priority=1)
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
                return httpx.Response(
                    200,
                    json={
                        "id": 71446,
                        "name": "Money Heist",
                        "original_name": "La casa de papel",
                        "first_air_date": "2017-05-02",
                        "aggregate_credits": {
                            "cast": [
                                {"name": "Úrsula", "order": 0, "total_episode_count": 41, "roles": [{"character": "Tokio", "episode_count": 41}]},
                                {"name": "Miguel", "order": 1, "total_episode_count": 41, "roles": [{"character": "Río", "episode_count": 41}]},
                            ]
                        },
                        "alternative_titles": {"results": []},
                    },
                )
            return httpx.Response(404)

        settings = _v2_settings(tmp_path)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            svc = SearchServiceV2(
                settings,
                http_client=client,
                character_discovery=CharacterDiscoveryService(settings, gemini=CountingGemini()),
            )
            res1, plan1 = await svc.resolve_and_plan("Money Heist", use_cache=True)
            res2, plan2 = await svc.resolve_and_plan("Money Heist", use_cache=True)

        assert res1.resolved_media is not None
        assert plan1.analysis_cached is False
        assert plan2.analysis_cached is True
        assert call_counts["gemini"] == 1

    @pytest.mark.asyncio
    async def test_gemini_503_switches_once_to_alternative_model_and_disables_sdk_retries(self, tmp_path):
        settings = _v2_settings(
            tmp_path,
            gemini_model="gemini-3.5-flash-lite",
            gemini_fallback_model="gemini-3.1-flash-lite",
        )
        provider = GeminiProvider(settings)
        client = provider._get_client()
        # Verify hidden SDK 5-attempt retry storm is disabled
        assert client._api_client._http_options.retry_options.attempts == 1

        called_models: list[str] = []

        def fake_generate_sync(prompt: str, model_name: str):
            called_models.append(model_name)
            if model_name == "gemini-3.5-flash-lite":
                raise genai_errors.APIError(503, {"error": {"message": "overloaded"}}, None)
            return GeminiAnalysisOutput(
                characters=[GeminiCharacterSelection(character_id="c1", search_names=["Tokyo"], priority=1)],
                character_pairs=[],
            )

        provider._generate_sync = fake_generate_sync  # type: ignore[method-assign]
        out, status, err = await provider.analyze_media(self._sample_media())
        assert status == PlatformStatus.SUCCESS
        assert err is None
        assert out is not None
        assert called_models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        assert provider.last_used_model == "gemini-3.1-flash-lite"
        assert provider.last_attempt_count == 2
        provider.close()

    @pytest.mark.asyncio
    async def test_gemini_503_on_both_models_stops_after_two_attempts_without_looping(self, tmp_path):
        settings = _v2_settings(
            tmp_path,
            gemini_model="gemini-3.5-flash-lite",
            gemini_fallback_model="gemini-3.1-flash-lite",
        )
        provider = GeminiProvider(settings)
        called_models: list[str] = []

        def always_503(prompt: str, model_name: str):
            called_models.append(model_name)
            raise genai_errors.APIError(503, {"error": {"message": "unavailable"}}, None)

        provider._generate_sync = always_503  # type: ignore[method-assign]
        out, status, err = await provider.analyze_media(self._sample_media())
        assert out is None
        assert status == PlatformStatus.PROVIDER_ERROR
        assert "503" in (err or "")
        assert called_models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
        assert provider.last_attempt_count == 2
        provider.close()

    def test_search_service_v2_lifecycle_across_event_loops_never_raises(self, tmp_path):
        settings = _v2_settings(tmp_path)
        svc = SearchServiceV2(settings)

        async def _touch_client() -> int:
            client = svc._get_client()
            async with svc._get_coalesce_lock():
                return id(client)

        id1 = asyncio.run(_touch_client())
        id2 = asyncio.run(_touch_client())
        assert id1 != id2
        # Closing inside a new event loop must never raise RuntimeError: Event loop is closed
        asyncio.run(svc.close())
