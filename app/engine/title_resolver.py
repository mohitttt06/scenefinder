"""TMDB-backed movie and television series identification and disambiguation."""

import asyncio
import difflib
import math
import re
from typing import Literal

import httpx

from app.config import Settings
from app.engine.normalizer import normalize_for_matching, normalize_user_query
from app.models import PlatformStatus
from app.models_v2 import TitleResolutionResult, TmdbMediaDetails, TmdbSearchCandidate
from app.providers.tmdb import TmdbProvider

YEAR_SUFFIX_RE = re.compile(r"(?:\(\s*((?:19|20)\d{2})\s*\)|\b((?:19|20)\d{2})\b)$")
SEASON_REF_RE = re.compile(
    r"\b(?:season\s*\d+|s\d{1,2}(?:e\d{1,2})?)\b", re.IGNORECASE
)


def parse_title_query_hints(raw_query: str) -> tuple[str, int | None]:
    """Extract clean title search string and optional trailing year from user input."""
    normalized = normalize_user_query(raw_query)
    # Remove season markers like 'Season 1' or 'S02' before TMDB title lookup
    cleaned = SEASON_REF_RE.sub(" ", normalized)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -:,")

    year: int | None = None
    ym = YEAR_SUFFIX_RE.search(cleaned)
    if ym:
        year_str = ym.group(1) or ym.group(2)
        if year_str:
            candidate_year = int(year_str)
            # Only strip trailing year when there is title text before it (so '2012' stays '2012')
            prefix = cleaned[: ym.start()].strip(" -:,")
            if prefix:
                year = candidate_year
                cleaned = prefix

    return (cleaned or normalized), year


def score_tmdb_candidate(
    candidate: TmdbSearchCandidate,
    query_title: str,
    target_year: int | None = None,
) -> float:
    """Rank TMDB candidate by title/original-title similarity, year match, and vote support."""
    q_norm = normalize_for_matching(query_title)
    t_norm = normalize_for_matching(candidate.title)
    o_norm = normalize_for_matching(candidate.original_title or "")

    best_text_score = 0.0
    for cand_norm in (t_norm, o_norm):
        if not cand_norm:
            continue
        if cand_norm == q_norm:
            best_text_score = max(best_text_score, 60.0)
        else:
            ratio = difflib.SequenceMatcher(None, q_norm, cand_norm).ratio()
            q_tokens = set(q_norm.split())
            c_tokens = set(cand_norm.split())
            overlap = (len(q_tokens & c_tokens) / len(q_tokens)) if q_tokens else 0.0
            if q_norm in cand_norm or cand_norm in q_norm:
                best_text_score = max(best_text_score, 38.0 + 14.0 * ratio)
            else:
                best_text_score = max(best_text_score, 32.0 * overlap + 18.0 * ratio)

    # Reject very weak matches early
    if best_text_score < 24.0:
        return round(best_text_score, 2)

    # Require reasonable engagement so 0-vote homonyms don't outrank real titles
    popularity_bonus = min(14.0, math.log10(max(1, candidate.vote_count) + 1) * 3.8)
    pop_tiebreak = min(4.0, math.log10(max(1.0, candidate.popularity) + 1) * 1.5)

    year_bonus = 0.0
    if target_year is not None and candidate.release_year is not None:
        diff = abs(candidate.release_year - target_year)
        if diff == 0:
            year_bonus = 30.0
        elif diff == 1:
            year_bonus = 12.0
        elif diff >= 3:
            year_bonus = -15.0

    return round(best_text_score + popularity_bonus + pop_tiebreak + year_bonus, 2)


def _is_genuinely_ambiguous(
    ranked: list[TmdbSearchCandidate],
    query_title: str,
    target_year: int | None,
) -> bool:
    """Return True only when top candidates are genuinely close and distinct titles/years."""
    if len(ranked) < 2 or target_year is not None:
        return False
    first, second = ranked[0], ranked[1]
    if first.match_score < 50.0 or second.match_score < 50.0:
        return False

    q_norm = normalize_for_matching(query_title)
    first_exact = q_norm in {
        normalize_for_matching(first.title),
        normalize_for_matching(first.original_title or ""),
    }
    second_exact = q_norm in {
        normalize_for_matching(second.title),
        normalize_for_matching(second.original_title or ""),
    }
    if first_exact and second_exact:
        # Both are exact title matches with meaningful engagement and close score
        if second.vote_count >= 100 and (first.match_score - second.match_score) <= 6.0:
            return True
    return False


class TitleResolver:
    """Resolves user input to factual TMDB movie/TV details or surfaces ambiguity."""

    def __init__(self, settings: Settings, tmdb: TmdbProvider | None = None) -> None:
        self.settings = settings
        self.tmdb = tmdb or TmdbProvider(settings)

    async def resolve(
        self,
        client: httpx.AsyncClient,
        raw_query: str,
        *,
        tmdb_id: int | None = None,
        media_type: Literal["movie", "tv"] | None = None,
    ) -> TitleResolutionResult:
        """Identify the intended movie or series using TMDB search and details endpoints."""
        if not self.tmdb.is_configured():
            return TitleResolutionResult(
                status="missing_credentials",
                message="TMDB_API_KEY is not configured; falling back to keyword-only scenepack search.",
            )

        # Direct selection when user picked from ambiguity candidates
        if tmdb_id is not None and media_type is not None:
            details, err_status, err_msg = await self.tmdb.fetch_media_details(
                client, tmdb_id, media_type
            )
            if details is not None:
                return TitleResolutionResult(
                    status="resolved",
                    resolved_media=details,
                    tmdb_requests=1,
                )
            return TitleResolutionResult(
                status=_map_tmdb_status(err_status),
                message=err_msg or "Unable to fetch TMDB media details.",
                tmdb_requests=1,
            )

        clean_title, target_year = parse_title_query_hints(raw_query)

        # Concurrently search movies and TV series (2 TMDB calls)
        (movie_hits, m_err, m_msg), (tv_hits, tv_err, tv_msg) = await asyncio.gather(
            self.tmdb.search_media(client, clean_title, "movie", year=target_year),
            self.tmdb.search_media(client, clean_title, "tv", year=target_year),
        )
        req_count = 2

        # Retry without year filter if year-restricted search returned zero hits
        if target_year is not None and not movie_hits and not tv_hits and m_err is None and tv_err is None:
            (movie_hits, m_err, m_msg), (tv_hits, tv_err, tv_msg) = await asyncio.gather(
                self.tmdb.search_media(client, clean_title, "movie"),
                self.tmdb.search_media(client, clean_title, "tv"),
            )
            req_count += 2

        if not movie_hits and not tv_hits:
            if m_err is not None or tv_err is not None:
                return TitleResolutionResult(
                    status=_map_tmdb_status(m_err or tv_err),
                    message=m_msg or tv_msg or "TMDB search failed.",
                    tmdb_requests=req_count,
                )
            return TitleResolutionResult(
                status="not_found",
                message="No matching movie or TV series found on TMDB; running keyword search.",
                tmdb_requests=req_count,
            )

        all_candidates = [
            cand.model_copy(
                update={"match_score": score_tmdb_candidate(cand, clean_title, target_year)}
            )
            for cand in [*movie_hits, *tv_hits]
        ]
        ranked = sorted(
            all_candidates,
            key=lambda c: (-c.match_score, -c.vote_count, -c.popularity),
        )

        # Require minimum confidence so character-only searches like 'Thomas Shelby' do not misresolve
        top = ranked[0]
        if top.match_score < 42.0 or (top.vote_count < 3 and top.match_score < 62.0):
            return TitleResolutionResult(
                status="not_found",
                candidates=ranked[:4],
                message="Input did not confidently match a TMDB title; running keyword search.",
                tmdb_requests=req_count,
            )

        ambiguous = _is_genuinely_ambiguous(ranked, clean_title, target_year)
        details, d_err, d_msg = await self.tmdb.fetch_media_details(
            client, top.tmdb_id, top.media_type
        )
        req_count += 1

        if details is None:
            return TitleResolutionResult(
                status=_map_tmdb_status(d_err),
                candidates=ranked[:5],
                message=d_msg or "Failed to load TMDB cast and details.",
                tmdb_requests=req_count,
            )

        return TitleResolutionResult(
            status="ambiguous" if ambiguous else "resolved",
            resolved_media=details,
            candidates=ranked[:5],
            message=(
                "Multiple matching titles found; showing top match with alternate candidates."
                if ambiguous
                else None
            ),
            tmdb_requests=req_count,
        )


def _map_tmdb_status(
    err_status: PlatformStatus | None,
) -> Literal[
    "resolved",
    "ambiguous",
    "not_found",
    "missing_credentials",
    "provider_error",
    "rate_limited",
    "timeout",
]:
    if err_status == PlatformStatus.MISSING_CREDENTIALS:
        return "missing_credentials"
    if err_status == PlatformStatus.RATE_LIMITED:
        return "rate_limited"
    if err_status == PlatformStatus.TIMEOUT:
        return "timeout"
    return "provider_error"
