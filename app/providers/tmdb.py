"""TMDB API v3 provider for factual movie/series identification and character discovery."""

import re
from typing import Any, Literal

import httpx

from app.config import Settings
from app.engine.normalizer import normalize_for_matching
from app.models import PlatformStatus
from app.models_v2 import TmdbCharacter, TmdbMediaDetails, TmdbSearchCandidate
from app.providers.base import request_json_with_retry

TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w185"

GENERIC_ROLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(?:self|himself|herself|themselves)$", re.IGNORECASE),
    re.compile(r"^(?:narrator|announcer|reporter|news\s+anchor)$", re.IGNORECASE),
    re.compile(r"^(?:extra|background|unnamed|unknown|crowd|stand[\s-]?in)$", re.IGNORECASE),
    re.compile(
        r"^(?:guard|cop|officer|police(?:\s+officer)?|detective|soldier|henchman|thug|"
        r"waiter|waitress|bartender|doctor|nurse|driver|pilot|passenger|student|"
        r"teacher|lawyer|judge|clerk|receptionist|bodyguard|agent|hostage)\s*(?:#?\d+)?$",
        re.IGNORECASE,
    ),
)


def _clean_character_name(raw_name: str) -> tuple[str, list[str]]:
    """Strip '(voice)'/'(uncredited)' noise and split multi-role '/' entries."""
    cleaned = re.sub(
        r"\((?:voice|uncredited|archive\s+footage|credit\s+only|scenes?\s+deleted|"
        r"special\s+appearance|guest\s+appearance|cameo)\)",
        "",
        raw_name,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -/,")
    if not cleaned:
        return "", []

    parts = [p.strip() for p in re.split(r"\s*/\s*", cleaned) if p.strip()]
    primary = parts[0] if parts else cleaned
    aliases = [p for p in parts[1:] if p and p.casefold() != primary.casefold()]

    # Extract quoted nicknames like `Sergio 'The Professor' Marquina` -> alias `The Professor`
    nick_matches = re.findall(r"['\"]([^'\"]{2,32})['\"]", primary)
    for nick in nick_matches:
        nick_clean = nick.strip()
        if nick_clean and nick_clean not in aliases:
            aliases.append(nick_clean)
    # Also add unquoted clean version if nickname was embedded
    if nick_matches:
        without_quotes = re.sub(r"\s*['\"][^'\"]+['\"]\s*", " ", primary).strip()
        without_quotes = re.sub(r"\s+", " ", without_quotes)
        if without_quotes and without_quotes.casefold() != primary.casefold():
            aliases.append(without_quotes)

    return primary, aliases


def is_generic_role(role_name: str) -> bool:
    """Return True if a character name is purely generic background/uncredited filler."""
    norm = role_name.strip()
    if not norm or len(norm) < 2:
        return True
    return any(pat.match(norm) for pat in GENERIC_ROLE_PATTERNS)


def _extract_year(date_str: str | None) -> int | None:
    if not date_str or len(date_str) < 4:
        return None
    try:
        year = int(date_str[:4])
        return year if 1880 <= year <= 2100 else None
    except ValueError:
        return None


def _build_image_url(path: str | None) -> str | None:
    if not path or not isinstance(path, str) or not path.startswith("/"):
        return None
    return f"{TMDB_IMAGE_BASE}{path}"


class TmdbProvider:
    """Official TMDB v3 API client supporting movie/TV search, details, credits, and alt titles."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def is_configured(self) -> bool:
        return self.settings.tmdb_configured

    def _auth(self) -> tuple[dict[str, Any], dict[str, str]]:
        key = self.settings.tmdb_api_key.strip()
        if key.startswith("eyJ"):
            return {}, {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        return {"api_key": key}, {"Accept": "application/json"}

    async def _get(
        self,
        client: httpx.AsyncClient,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, PlatformStatus | None, str | None]:
        if not self.is_configured():
            return None, PlatformStatus.MISSING_CREDENTIALS, "TMDB_API_KEY is not configured."

        auth_params, headers = self._auth()
        merged_params = {**auth_params, **(params or {})}
        base_url = self.settings.tmdb_base_url.rstrip("/") or TMDB_BASE_URL
        _, payload, err_status, err_msg = await request_json_with_retry(
            client,
            "GET",
            f"{base_url}{path}",
            params=merged_params,
            headers=headers,
            max_retries=self.settings.http_max_retries,
        )
        if err_status is not None or payload is None:
            return None, err_status or PlatformStatus.PROVIDER_ERROR, err_msg
        return payload, None, None

    async def search_media(
        self,
        client: httpx.AsyncClient,
        query: str,
        media_type: Literal["movie", "tv"],
        *,
        year: int | None = None,
    ) -> tuple[list[TmdbSearchCandidate], PlatformStatus | None, str | None]:
        """Search TMDB movies or TV series."""
        params: dict[str, Any] = {
            "query": query,
            "include_adult": "false",
            "language": self.settings.tmdb_language,
            "page": 1,
        }
        if year is not None:
            params["primary_release_year" if media_type == "movie" else "first_air_date_year"] = year

        payload, err_status, err_msg = await self._get(client, f"/search/{media_type}", params=params)
        if err_status is not None or payload is None:
            return [], err_status, err_msg

        results = payload.get("results", [])
        if not isinstance(results, list):
            return [], PlatformStatus.PROVIDER_ERROR, f"Malformed TMDB /search/{media_type} response."

        candidates: list[TmdbSearchCandidate] = []
        for entry in results[:10]:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), int):
                continue
            title_field = "title" if media_type == "movie" else "name"
            orig_field = "original_title" if media_type == "movie" else "original_name"
            date_field = "release_date" if media_type == "movie" else "first_air_date"

            raw_title = str(entry.get(title_field) or "").strip()
            if not raw_title:
                continue
            orig_title = str(entry.get(orig_field) or "").strip() or None

            candidates.append(
                TmdbSearchCandidate(
                    tmdb_id=entry["id"],
                    media_type=media_type,
                    title=raw_title,
                    original_title=orig_title,
                    release_year=_extract_year(entry.get(date_field)),
                    overview=str(entry.get("overview") or "").strip() or None,
                    original_language=str(entry.get("original_language") or "").strip() or None,
                    popularity=float(entry.get("popularity") or 0.0),
                    vote_count=int(entry.get("vote_count") or 0),
                    poster_url=_build_image_url(entry.get("poster_path")),
                )
            )
        return candidates, None, None

    async def fetch_media_details(
        self,
        client: httpx.AsyncClient,
        tmdb_id: int,
        media_type: Literal["movie", "tv"],
    ) -> tuple[TmdbMediaDetails | None, PlatformStatus | None, str | None]:
        """Fetch details, factual cast credits (aggregate for TV), and alternative titles."""
        append = (
            "credits,alternative_titles"
            if media_type == "movie"
            else "aggregate_credits,alternative_titles"
        )
        payload, err_status, err_msg = await self._get(
            client,
            f"/{media_type}/{tmdb_id}",
            params={
                "language": self.settings.tmdb_language,
                "append_to_response": append,
            },
        )
        if err_status is not None or payload is None:
            return None, err_status, err_msg

        title_field = "title" if media_type == "movie" else "name"
        orig_field = "original_title" if media_type == "movie" else "original_name"
        date_field = "release_date" if media_type == "movie" else "first_air_date"

        official_title = str(payload.get(title_field) or "").strip()
        original_title = str(payload.get(orig_field) or "").strip() or None
        if not official_title:
            return None, PlatformStatus.PROVIDER_ERROR, "TMDB details response missing title."

        # Alternative titles (TMDB uses 'titles' for movies, 'results' for TV)
        alt_block = payload.get("alternative_titles") or {}
        raw_alts = []
        if isinstance(alt_block, dict):
            raw_alts = alt_block.get("titles") or alt_block.get("results") or []
        alt_titles = _extract_alternative_titles(official_title, original_title, raw_alts)

        # Credits extraction
        if media_type == "movie":
            credits_block = payload.get("credits") or {}
            characters = _extract_movie_characters(
                credits_block.get("cast", []) if isinstance(credits_block, dict) else [],
                max_candidates=self.settings.tmdb_max_cast_candidates,
            )
        else:
            agg_block = payload.get("aggregate_credits") or {}
            characters = _extract_tv_characters(
                agg_block.get("cast", []) if isinstance(agg_block, dict) else [],
                max_candidates=self.settings.tmdb_max_cast_candidates,
            )

        return (
            TmdbMediaDetails(
                tmdb_id=tmdb_id,
                media_type=media_type,
                title=official_title,
                original_title=original_title,
                alternative_titles=alt_titles,
                release_year=_extract_year(payload.get(date_field)),
                original_language=str(payload.get("original_language") or "").strip() or None,
                overview=str(payload.get("overview") or "").strip() or None,
                number_of_seasons=(
                    int(payload["number_of_seasons"])
                    if isinstance(payload.get("number_of_seasons"), int)
                    else None
                ),
                poster_url=_build_image_url(payload.get("poster_path")),
                characters=characters,
            ),
            None,
            None,
        )


def _extract_alternative_titles(
    official_title: str,
    original_title: str | None,
    raw_alts: Any,
) -> list[str]:
    if not isinstance(raw_alts, list):
        return []
    seen = {normalize_for_matching(official_title)}
    if original_title:
        seen.add(normalize_for_matching(original_title))

    preferred_countries = {"US", "GB", "IN", "ES", "JP", "KR", "FR", "DE", ""}
    prioritized: list[str] = []
    others: list[str] = []

    for item in raw_alts:
        if not isinstance(item, dict):
            continue
        t = str(item.get("title") or "").strip()
        norm = normalize_for_matching(t)
        if not t or not norm or norm in seen:
            continue
        seen.add(norm)
        cc = str(item.get("iso_3166_1") or "").upper()
        if cc in preferred_countries:
            prioritized.append(t)
        else:
            others.append(t)

    return (prioritized + others)[:10]


def _make_character_id(index: int, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", normalize_for_matching(name)).strip("_")[:24]
    return f"char_{index}_{slug or 'role'}"


def _extract_movie_characters(cast: Any, max_candidates: int) -> list[TmdbCharacter]:
    if not isinstance(cast, list):
        return []

    seen_names: dict[str, TmdbCharacter] = {}
    for entry in cast:
        if not isinstance(entry, dict):
            continue
        raw_char = str(entry.get("character") or "").strip()
        if not raw_char:
            continue
        primary, aliases = _clean_character_name(raw_char)
        if not primary or is_generic_role(primary):
            continue

        actor_name = str(entry.get("name") or "").strip() or None
        order = int(entry.get("order")) if isinstance(entry.get("order"), int) else 999
        profile_url = _build_image_url(entry.get("profile_path"))
        # Balanced importance: billing order dominates (not actor popularity alone)
        importance = round(max(0.0, 100.0 - order * 2.5), 2)

        key = normalize_for_matching(primary)
        if not key:
            continue
        if key in seen_names:
            existing = seen_names[key]
            merged_aliases = list(dict.fromkeys([*existing.aliases_from_credits, *aliases]))
            seen_names[key] = existing.model_copy(
                update={
                    "aliases_from_credits": merged_aliases,
                    "cast_order": min(existing.cast_order, order),
                    "importance_score": max(existing.importance_score, importance),
                }
            )
            continue

        seen_names[key] = TmdbCharacter(
            character_id=_make_character_id(len(seen_names) + 1, primary),
            name=primary,
            aliases_from_credits=aliases,
            actor_name=actor_name,
            cast_order=order,
            episode_count=None,
            profile_url=profile_url,
            importance_score=importance,
        )

    ranked = sorted(seen_names.values(), key=lambda c: (-c.importance_score, c.cast_order))
    return ranked[:max_candidates]


def _extract_tv_characters(cast: Any, max_candidates: int) -> list[TmdbCharacter]:
    if not isinstance(cast, list):
        return []

    max_ep = 1
    for entry in cast:
        if isinstance(entry, dict) and isinstance(entry.get("total_episode_count"), int):
            max_ep = max(max_ep, entry["total_episode_count"])

    seen_names: dict[str, TmdbCharacter] = {}
    for idx, entry in enumerate(cast):
        if not isinstance(entry, dict):
            continue
        actor_name = str(entry.get("name") or "").strip() or None
        order = int(entry.get("order")) if isinstance(entry.get("order"), int) else idx
        profile_url = _build_image_url(entry.get("profile_path"))
        total_eps = (
            int(entry["total_episode_count"])
            if isinstance(entry.get("total_episode_count"), int)
            else None
        )

        roles = entry.get("roles")
        if not isinstance(roles, list) or not roles:
            raw_char = str(entry.get("character") or "").strip()
            roles_list = [{"character": raw_char, "episode_count": total_eps}] if raw_char else []
        else:
            roles_list = roles

        # Handle an actor playing multiple distinct roles cleanly
        for role_obj in roles_list:
            if not isinstance(role_obj, dict):
                continue
            raw_char = str(role_obj.get("character") or "").strip()
            if not raw_char:
                continue
            primary, aliases = _clean_character_name(raw_char)
            if not primary or is_generic_role(primary):
                continue

            ep_count = (
                int(role_obj["episode_count"])
                if isinstance(role_obj.get("episode_count"), int)
                else total_eps
            )
            ep_ratio = (ep_count / max_ep) if (ep_count is not None and max_ep > 0) else 0.0
            order_score = max(0.0, 60.0 - order * 1.6)
            importance = round(order_score + ep_ratio * 40.0, 2)

            key = normalize_for_matching(primary)
            if not key:
                continue
            if key in seen_names:
                existing = seen_names[key]
                merged_aliases = list(dict.fromkeys([*existing.aliases_from_credits, *aliases]))
                best_ep = max(existing.episode_count or 0, ep_count or 0) or None
                seen_names[key] = existing.model_copy(
                    update={
                        "aliases_from_credits": merged_aliases,
                        "cast_order": min(existing.cast_order, order),
                        "episode_count": best_ep,
                        "importance_score": max(existing.importance_score, importance),
                    }
                )
                continue

            seen_names[key] = TmdbCharacter(
                character_id=_make_character_id(len(seen_names) + 1, primary),
                name=primary,
                aliases_from_credits=aliases,
                actor_name=actor_name,
                cast_order=order,
                episode_count=ep_count,
                profile_url=profile_url,
                importance_score=importance,
            )

    ranked = sorted(seen_names.values(), key=lambda c: (-c.importance_score, c.cast_order))
    return ranked[:max_candidates]
