"""Unit tests for query generation, normalization, filtering, ranking, dedup, and quality."""

import pytest

from app.engine.deduplication import (
    deduplicate_instagram_results,
    deduplicate_youtube_results,
)
from app.engine.normalizer import (
    MAX_QUERY_LENGTH,
    build_hashtag_slug,
    normalize_user_query,
    parse_iso8601_duration,
    validate_and_normalize_instagram_url,
    validate_and_normalize_youtube_url,
)
from app.engine.query_generator import generate_queries
from app.engine.ranking import rank_youtube_results
from app.engine.relevance import filter_instagram_results, filter_youtube_results
from app.models import InstagramResult, YouTubeResult
from app.providers.youtube import extract_claimed_quality


class TestNormalizationAndQueries:
    def test_whitespace_and_unicode_normalization(self):
        assert normalize_user_query("  Peaky   Blinders \t ") == "Peaky Blinders"
        assert normalize_user_query("Léon:  The Professional") == "Léon: The Professional"

    def test_empty_and_excessively_long_queries_rejected(self):
        with pytest.raises(ValueError):
            normalize_user_query("")
        with pytest.raises(ValueError):
            normalize_user_query("   \t\n  ")
        with pytest.raises(ValueError):
            normalize_user_query("a" * (MAX_QUERY_LENGTH + 1))

    def test_hashtag_normalization_punctuation_and_unicode(self):
        assert build_hashtag_slug("Mr. Robot") == "mrrobot"
        assert build_hashtag_slug("Schindler's List") == "schindlerslist"
        assert build_hashtag_slug("Spider-Man: No Way Home") == "spidermannowayhome"
        assert build_hashtag_slug("Léon") == "leon"
        assert build_hashtag_slug("기생충") == "기생충"

    def test_generate_queries_preserves_season_year_and_dedupes(self):
        gq = generate_queries(
            "  Breaking   Bad  Season 5 (2012) ",
            youtube_limit=4,
            instagram_web_limit=4,
        )
        assert gq.normalized_query == "Breaking Bad Season 5 (2012)"
        assert gq.youtube_queries[0] == "Breaking Bad Season 5 (2012) scenepack"
        assert len(gq.youtube_queries) == 4
        assert gq.instagram_hashtags[0] == "#breakingbadseason52012scenepack"
        assert len(set(q.lower() for q in gq.youtube_queries)) == len(gq.youtube_queries)
        assert len(set(q.lower() for q in gq.instagram_web_queries)) == len(gq.instagram_web_queries)


class TestURLValidationAndNormalization:
    def test_youtube_url_variants(self):
        assert validate_and_normalize_youtube_url("dQw4w9WgXcQ") == (
            "dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        assert validate_and_normalize_youtube_url("https://youtu.be/abc123DEF45?t=30") == (
            "abc123DEF45",
            "https://www.youtube.com/watch?v=abc123DEF45",
        )
        assert validate_and_normalize_youtube_url(
            "https://m.youtube.com/shorts/xyz987ABC12?feature=share"
        ) == ("xyz987ABC12", "https://www.youtube.com/watch?v=xyz987ABC12")
        assert validate_and_normalize_youtube_url("https://www.youtube.com/results?search_query=test") is None
        assert validate_and_normalize_youtube_url("https://evil.com/watch?v=dQw4w9WgXcQ") is None
        assert validate_and_normalize_youtube_url("javascript:alert(1)") is None

    def test_instagram_url_variants_and_rejections(self):
        assert validate_and_normalize_instagram_url(
            "https://www.instagram.com/reel/C9xYz12AbCd/?igsh=MzRlODBiNWFlZA=="
        ) == ("C9xYz12AbCd", "reel", "https://www.instagram.com/reel/C9xYz12AbCd/")
        assert validate_and_normalize_instagram_url(
            "http://instagram.com/p/AbCdEf12345/?utm_source=ig_web_copy_link"
        ) == ("AbCdEf12345", "post", "https://www.instagram.com/p/AbCdEf12345/")
        assert validate_and_normalize_instagram_url(
            "https://www.instagram.com/someeditor/reel/R12345abcde/"
        ) == ("R12345abcde", "reel", "https://www.instagram.com/reel/R12345abcde/")

        # Reject non-post/reel URLs
        assert validate_and_normalize_instagram_url("https://www.instagram.com/explore/tags/interstellar/") is None
        assert validate_and_normalize_instagram_url("https://www.instagram.com/popular/interstellarscenepack/") is None
        assert validate_and_normalize_instagram_url("https://www.instagram.com/peakyblinders/") is None
        assert validate_and_normalize_instagram_url("https://example.com/reel/C9xYz12AbCd/") is None

    def test_iso_duration_parsing(self):
        assert parse_iso8601_duration("PT4M13S") == (253, "4:13")
        assert parse_iso8601_duration("PT1H02M05S") == (3725, "1:02:05")
        assert parse_iso8601_duration("PT45S") == (45, "0:45")
        assert parse_iso8601_duration(None) == (None, None)
        assert parse_iso8601_duration("INVALID") == (None, None)


class TestRelevanceFilteringAndQuality:
    def _yt(self, vid: str, title: str, desc: str = "", definition=None, duration=120) -> YouTubeResult:
        return YouTubeResult(
            video_id=vid,
            url=f"https://www.youtube.com/watch?v={vid}",
            title=title,
            description=desc or None,
            definition=definition,
            duration_seconds=duration,
            claimed_quality=extract_claimed_quality(title, desc),
            retrieved_at="2026-12-13T00:00:00+00:00",
        )

    def test_accepts_genuine_scenepack_even_with_word_edit(self):
        candidates = [
            self._yt(
                "vid00000001",
                "Peaky Blinders 4K Scenepack - Clips for Edits (No Watermark)",
                "Raw clips for your Peaky Blinders edits. Link in description.",
                definition="hd",
            ),
            self._yt(
                "vid00000002",
                "Thomas Shelby Scene Pack 1080p | Peaky Blinders clips for edit",
                "Peaky Blinders season 1-6 clean clips.",
            ),
        ]
        filtered = filter_youtube_results(candidates, "Peaky Blinders")
        assert len(filtered) == 2
        assert "4K (creator-claimed)" in filtered[0].claimed_quality
        assert "No Watermark (creator-claimed)" in filtered[0].claimed_quality

    def test_rejects_false_positives_and_other_movies(self):
        candidates = [
            self._yt("bad00000001", "Interstellar Ending Explained & Movie Review"),
            self._yt("bad00000002", "Interstellar Official Trailer #1 (2014)"),
            self._yt("bad00000003", "Interstellar Cast Interview & Behind the Scenes"),
            self._yt("bad00000004", "How to Edit Like Interstellar - After Effects Tutorial"),
            self._yt("bad00000005", "Interstellar Fan Edit | Cornfield Chase Tribute"),
            self._yt("bad00000006", "Oppenheimer 4K Scenepack (Inspired by Interstellar)"),
            self._yt("good0000001", "Interstellar 4K Scenepack | Cooper & Murph Clips for Edits"),
        ]
        filtered = filter_youtube_results(candidates, "Interstellar")
        assert [item.video_id for item in filtered] == ["good0000001"]

    def test_instagram_filtering_handles_missing_caption_and_hashtags(self):
        ig_good = InstagramResult(
            media_id="IGGOOD12345",
            url="https://www.instagram.com/reel/IGGOOD12345/",
            content_type="reel",
            caption="Breaking Bad Walter White 4K scenepack #breakingbadscenepack",
            matched_hashtag="#breakingbadscenepack",
            matched_queries=["site:instagram.com/reel/ Breaking Bad scenepack"],
            provider="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        ig_unrelated = InstagramResult(
            media_id="IGBAD123456",
            url="https://www.instagram.com/p/IGBAD123456/",
            content_type="post",
            caption="Breaking News today in cinema",
            matched_queries=["site:instagram.com/p/ Breaking Bad scenepack"],
            provider="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        ig_missing_caption = InstagramResult(
            media_id="IGNOCAP1234",
            url="https://www.instagram.com/reel/IGNOCAP1234/",
            content_type="reel",
            caption=None,
            matched_hashtag="#breakingbadscenepack",
            matched_queries=["site:instagram.com/reel/ Breaking Bad scenepack"],
            provider="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        filtered = filter_instagram_results(
            [ig_good, ig_unrelated, ig_missing_caption], "Breaking Bad"
        )
        ids = [i.media_id for i in filtered]
        assert "IGGOOD12345" in ids
        assert "IGBAD123456" not in ids
        assert "IGNOCAP1234" in ids

    def test_deduplication_never_merges_distinct_ids_with_same_title(self):
        r1 = self._yt("vid00000011", "Breaking Bad 4K Scenepack")
        r1 = r1.model_copy(update={"matched_queries": ["q1"]})
        r2 = self._yt("vid00000011", "Breaking Bad 4K Scenepack", desc="Filled desc")
        r2 = r2.model_copy(update={"matched_queries": ["q2"]})
        r3 = self._yt("vid00000022", "Breaking Bad 4K Scenepack")

        deduped = deduplicate_youtube_results([r1, r2, r3])
        assert len(deduped) == 2
        merged = next(d for d in deduped if d.video_id == "vid00000011")
        assert merged.matched_queries == ["q1", "q2"]
        assert merged.description == "Filled desc"

    def test_instagram_dedup_prefers_reel_and_richer_caption(self):
        a = InstagramResult(
            media_id="SC1234567",
            url="https://www.instagram.com/p/SC1234567/",
            content_type="post",
            caption="Short",
            matched_queries=["q1"],
            provider="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        b = InstagramResult(
            media_id="SC1234567",
            url="https://www.instagram.com/reel/SC1234567/",
            content_type="reel",
            caption="Much longer caption with #interstellarscenepack link in bio",
            matched_hashtag="#interstellarscenepack",
            matched_queries=["q2"],
            provider="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        deduped = deduplicate_instagram_results([a, b])
        assert len(deduped) == 1
        assert deduped[0].content_type == "reel"
        assert deduped[0].url == "https://www.instagram.com/reel/SC1234567/"
        assert deduped[0].matched_queries == ["q1", "q2"]

    def test_ranking_prioritizes_relevance_and_hd_over_views(self):
        high_views_weak = self._yt(
            "vidLowRel11",
            "Dark Knight clips for editing",
            duration=300,
        ).model_copy(update={"relevance_score": 6.0, "view_count": 5_000_000})
        best_pack = self._yt(
            "vidBest0001",
            "The Dark Knight 4K Scenepack | Joker & Batman Raw Clips",
            definition="hd",
            duration=300,
        ).model_copy(update={"relevance_score": 11.0, "view_count": 1_200})

        ranked = rank_youtube_results([high_views_weak, best_pack], limit=10)
        assert ranked[0].video_id == "vidBest0001"

    def test_concatenated_quality_claims_and_regular_4k_clip_rejection(self):
        claims = extract_claimed_quality("Fight Club 4k60fps Twixtor Scenepack", None)
        assert "4K (creator-claimed)" in claims
        assert "60fps (creator-claimed)" in claims
        assert "Twixtor (creator-claimed)" in claims

        regular_4k_clip = self._yt(
            "clip4k00001",
            "Interstellar 4K 2160p HDR | Docking Scene",
        )
        assert filter_youtube_results([regular_4k_clip], "Interstellar") == []

        ig_pack_without_word_scenepack = InstagramResult(
            media_id="IGPACK12345",
            url="https://www.instagram.com/p/IGPACK12345/",
            content_type="post",
            caption="The Narrator All Scenes | Fight Club (1999) | 4K 23.976fps Mega link",
            matched_queries=['site:instagram.com/p/ "Fight Club" scenepack'],
            provider="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        assert len(filter_instagram_results([ig_pack_without_word_scenepack], "Fight Club")) == 1

    def test_instagram_web_hit_rejects_grid_polluted_snippet_and_preserves_shortcode_case(self):
        from app.providers.web_search import _build_instagram_result_from_web_hit

        # Case 1: Polluted 'More posts' snippet from another show (Homelander reel with Breaking Bad snippet)
        homelander = _build_instagram_result_from_web_hit(
            url="https://www.instagram.com/reel/CiUOgeaoSZc/?igsh=abc",
            title="Homelander season 1 Badass scenes! -Best quality I could get!",
            snippet="Gus fring Scenepack (Breaking bad) DETAILS II LENGTH: 9:57",
            published_at=None,
            query='site:instagram.com/reel/ "Breaking Bad" scenepack',
            hashtags=["#breakingbadscenepack"],
            provider_name="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        assert homelander is not None
        assert homelander.media_id == "CiUOgeaoSZc"
        assert homelander.url == "https://www.instagram.com/reel/CiUOgeaoSZc/"
        assert homelander.caption == "Homelander season 1 Badass scenes! -Best quality I could get!"
        assert homelander.verification_status == "unverified_search_index"
        assert filter_instagram_results([homelander], "Breaking Bad") == []

        # Case 2: Same-show post where snippet is a different post from the creator's grid
        thomas = _build_instagram_result_from_web_hit(
            url="https://www.instagram.com/p/DWJJPaSDHCv/",
            title="♱ Thomas Shelby — peaky blinders: the immortal man link: https://mega. ...",
            snippet="Peaky Blinders Scenepacks ♡ John Shelby ♡ Season 3 All Scenes 928 MB",
            published_at=None,
            query='site:instagram.com/p/ intitle:"Peaky Blinders" (intitle:scenepack OR intitle:"scene pack")',
            hashtags=["#peakyblindersscenepack"],
            provider_name="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        assert thomas is not None
        assert "John Shelby" not in (thomas.caption or "")
        assert "Thomas Shelby" in (thomas.caption or "")

        # Case 3: Genuine continuation snippet preserves full caption and Mega link
        murph = _build_instagram_result_from_web_hit(
            url="https://www.instagram.com/p/Cn3RQB1riE1/",
            title="• murph & cooper scenepack 1080p | 16:58 | 183.7MB movie: interstellar ...",
            snippet="• murph & cooper scenepack 1080p | 16:58 | 183.7MB movie: interstellar (2014) link: https://mega.nz/file/Ol4AARDb",
            published_at=None,
            query='site:instagram.com/p/ intitle:"Interstellar" (intitle:scenepack OR intitle:"scene pack")',
            hashtags=["#interstellarscenepack"],
            provider_name="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        assert murph is not None
        assert "https://mega.nz/file/Ol4AARDb" in (murph.caption or "")

        # Case 4: Full episodes post rejected
        full_ep = _build_instagram_result_from_web_hit(
            url="https://www.instagram.com/p/CbyQlXRohaz/",
            title="peaky blinders S6 full episodes - link: https://mega.nz/folder/abc",
            snippet="peaky blinders S6 full episodes",
            published_at=None,
            query='site:instagram.com/p/ intitle:"Peaky Blinders"',
            hashtags=["#peakyblindersscenepack"],
            provider_name="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        assert full_ep is not None
        assert filter_instagram_results([full_ep], "Peaky Blinders") == []

        # Case 5: Username containing 'scenepacks' on a fan-edit reel should not trigger scenepack match
        fan_edit_handle = _build_instagram_result_from_web_hit(
            url="https://www.instagram.com/reel/DSwDrjHjC_s/",
            title="scenepacksbaby ✨ #interstellar #eternity #interstellaredit",
            snippet="@scenepacksbaby ✨. Interstellar is a 2014 epic science fiction drama film...",
            published_at=None,
            query='site:instagram.com/reel/ intitle:"Interstellar" (intitle:scenepack OR intitle:"scene pack")',
            hashtags=["#interstellarscenepack"],
            provider_name="serper",
            retrieved_at="2026-12-13T00:00:00+00:00",
        )
        assert fan_edit_handle is not None
        assert filter_instagram_results([fan_edit_handle], "Interstellar") == []
