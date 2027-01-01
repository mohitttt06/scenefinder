"""Validation and fallback logic turning TMDB + Gemini outputs into safe search profiles."""

import re
from typing import Iterable

from app.config import Settings
from app.engine.normalizer import normalize_for_matching
from app.models import PlatformStatus
from app.models_v2 import (
    CharacterPairProfile,
    CharacterProfile,
    GeminiAnalysisOutput,
    IntelligencePlan,
    TmdbCharacter,
    TmdbMediaDetails,
)
from app.providers.gemini import GeminiProvider

COMMON_AMBIGUOUS_WORDS = frozenset(
    {
        "tokyo",
        "tokio",
        "berlin",
        "rio",
        "nairobi",
        "denver",
        "lisbon",
        "lisboa",
        "stockholm",
        "estocolmo",
        "helsinki",
        "oslo",
        "palermo",
        "bogota",
        "manila",
        "marseille",
        "professor",
        "profesor",
        "cooper",
        "brand",
        "tom",
        "murph",
        "donald",
        "animal",
        "bunny",
        "preeti",
        "jack",
        "john",
        "mike",
        "jane",
        "gus",
        "marie",
        "hank",
        "mike",
        "skyler",
    }
)

UNSAFE_ALIAS_RE = re.compile(r"(?:https?://|www\.|<|>|javascript:|data:)", re.IGNORECASE)


def _sanitize_alias(raw: str, forbidden_norms: set[str]) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = re.sub(r"\s+", " ", raw).strip(" \"'.,;:")
    if not cleaned or len(cleaned) < 2 or len(cleaned) > 40:
        return None
    if UNSAFE_ALIAS_RE.search(cleaned):
        return None
    norm = normalize_for_matching(cleaned)
    if not norm or norm in forbidden_norms:
        return None
    return cleaned


def _dedupe_names(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in names:
        norm = normalize_for_matching(item)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(item)
    return out


def _looks_ambiguous(names: list[str], ai_flag: bool = False) -> bool:
    if ai_flag:
        return True
    for n in names:
        norm = normalize_for_matching(n)
        if not norm:
            continue
        tokens = norm.split()
        if len(tokens) == 1 and (norm in COMMON_AMBIGUOUS_WORDS or len(norm) <= 5):
            return True
    return False


HASHTAG_CLEAN_RE = re.compile(r"[^a-z0-9_]")


def _sanitize_hashtag(raw: str) -> str | None:
    if not isinstance(raw, str):
        return None
    if UNSAFE_ALIAS_RE.search(raw):
        return None
    slug = HASHTAG_CLEAN_RE.sub("", raw.strip().lstrip("#").casefold())
    if len(slug) < 3 or len(slug) > 40:
        return None
    return f"#{slug}"


ABBREV_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .:-]{1,14}$")
GENERIC_STOP_ABBREVS = frozenset({"the", "and", "part", "film", "movie", "series", "season", "edit", "clips"})


def extract_series_abbreviations(
    raw_output: GeminiAnalysisOutput,
    media: TmdbMediaDetails,
) -> list[str]:
    """Validate and deduplicate Gemini-suggested series/movie abbreviations (e.g. 'TVD')."""
    title_norms = {
        normalize_for_matching(media.title),
        normalize_for_matching(media.original_title or ""),
    }
    title_norms.discard("")
    cleaned: list[str] = []
    for raw in raw_output.series_abbreviations:
        if not isinstance(raw, str):
            continue
        candidate = re.sub(r"\s+", " ", raw).strip(" \"'.,;:")
        if not candidate or len(candidate) < 2 or len(candidate) > 15:
            continue
        if UNSAFE_ALIAS_RE.search(candidate) or not ABBREV_SAFE_RE.match(candidate):
            continue
        norm = normalize_for_matching(candidate)
        if not norm or norm in GENERIC_STOP_ABBREVS or norm in title_norms:
            continue
        cleaned.append(candidate)
    return _dedupe_names(cleaned)[:3]


def validate_gemini_analysis(
    media: TmdbMediaDetails,
    raw_output: GeminiAnalysisOutput,
    settings: Settings,
) -> tuple[list[CharacterProfile], list[CharacterPairProfile], list[str]]:
    """Strictly validate Gemini selections against factual TMDB characters."""
    warnings: list[str] = []
    tmdb_by_id: dict[str, TmdbCharacter] = {c.character_id: c for c in media.characters}

    forbidden_title_norms = {
        normalize_for_matching(media.title),
        normalize_for_matching(media.original_title or ""),
        *(normalize_for_matching(t) for t in media.alternative_titles),
    }
    forbidden_title_norms.discard("")

    characters: list[CharacterProfile] = []
    seen_char_ids: set[str] = set()
    seen_display_norms: set[str] = set()

    for sel in sorted(raw_output.characters, key=lambda c: c.priority):
        if len(characters) >= settings.gemini_max_characters:
            break
        tmdb_char = tmdb_by_id.get(sel.character_id)
        if tmdb_char is None:
            warnings.append(f"Rejected unknown Gemini character_id '{sel.character_id}'.")
            continue
        if sel.character_id in seen_char_ids:
            continue
        seen_char_ids.add(sel.character_id)

        raw_candidates = [
            *sel.search_names,
            tmdb_char.name,
            *tmdb_char.aliases_from_credits,
            *sel.aliases,
        ]
        sanitized: list[str] = []
        for cand in raw_candidates:
            safe = _sanitize_alias(cand, forbidden_title_norms)
            if safe:
                sanitized.append(safe)
        unique_names = _dedupe_names(sanitized)
        if not unique_names:
            unique_names = [tmdb_char.name]

        # Pick a display name that does not collide with an already selected character (e.g. Young Murph vs Murph)
        display_name = unique_names[0]
        if normalize_for_matching(display_name) in seen_display_norms:
            alt_display = next(
                (n for n in unique_names[1:] if normalize_for_matching(n) not in seen_display_norms),
                None,
            )
            if alt_display is None:
                continue
            display_name = alt_display
            unique_names = [display_name, *[n for n in unique_names if n != display_name]]

        seen_display_norms.add(normalize_for_matching(display_name))
        aliases = [n for n in unique_names[1:] if normalize_for_matching(n) != normalize_for_matching(display_name)]
        safe_hashtags = list(
            dict.fromkeys(h for h in (_sanitize_hashtag(x) for x in sel.hashtags) if h)
        )[:4]

        characters.append(
            CharacterProfile(
                character_id=tmdb_char.character_id,
                name=display_name,
                actor_name=tmdb_char.actor_name,
                aliases=aliases[:4],
                search_names=unique_names[:4],
                hashtags=safe_hashtags,
                is_ambiguous_name=_looks_ambiguous(unique_names, sel.is_ambiguous_name),
                priority=sel.priority,
                cast_order=tmdb_char.cast_order,
                episode_count=tmdb_char.episode_count,
                profile_url=tmdb_char.profile_url,
            )
        )

    char_profile_by_id = {c.character_id: c for c in characters}
    # Allow pairs referencing any factual TMDB character; promote missing pair members if needed
    pairs: list[CharacterPairProfile] = []
    seen_pair_sets: set[frozenset[str]] = set()

    for p in sorted(raw_output.character_pairs, key=lambda item: item.priority):
        if len(pairs) >= settings.gemini_max_pairs:
            break
        a_id = p.character_a_id.strip()
        b_id = p.character_b_id.strip()
        if not a_id or not b_id or a_id == b_id:
            continue
        if a_id not in tmdb_by_id or b_id not in tmdb_by_id:
            warnings.append(f"Rejected Gemini pair with unknown character IDs ({a_id}, {b_id}).")
            continue

        pair_key = frozenset((a_id, b_id))
        if pair_key in seen_pair_sets:
            continue
        seen_pair_sets.add(pair_key)

        prof_a = char_profile_by_id.get(a_id)
        prof_b = char_profile_by_id.get(b_id)
        name_a = prof_a.name if prof_a else tmdb_by_id[a_id].name
        name_b = prof_b.name if prof_b else tmdb_by_id[b_id].name

        # Canonical sorted IDs ensure reversed pairs (A,B) vs (B,A) share one pair_id
        ordered_ids = sorted((a_id, b_id))
        pair_id = f"pair__{ordered_ids[0]}__{ordered_ids[1]}"

        safe_pair_aliases: list[str] = []
        for pa in p.pair_aliases:
            safe = _sanitize_alias(pa, forbidden_title_norms)
            if safe:
                safe_pair_aliases.append(safe)

        safe_pair_hashtags = list(
            dict.fromkeys(h for h in (_sanitize_hashtag(x) for x in p.hashtags) if h)
        )[:4]

        pairs.append(
            CharacterPairProfile(
                pair_id=pair_id,
                character_a_id=a_id,
                character_b_id=b_id,
                character_a_name=name_a,
                character_b_name=name_b,
                display_name=f"{name_a} & {name_b}",
                relationship_type=re.sub(r"[^a-zA-Z0-9_ -]", "", p.relationship_type)[:32]
                or "dynamic_pair",
                priority=p.priority,
                pair_aliases=_dedupe_names(safe_pair_aliases)[:3],
                hashtags=safe_pair_hashtags,
            )
        )

    return characters, pairs, warnings


def build_tmdb_fallback_characters(
    media: TmdbMediaDetails,
    max_characters: int,
) -> list[CharacterProfile]:
    """Deterministic character fallback using factual TMDB cast when Gemini is unavailable."""
    profiles: list[CharacterProfile] = []
    for idx, c in enumerate(media.characters[:max_characters], start=1):
        names = _dedupe_names([c.name, *c.aliases_from_credits])
        profiles.append(
            CharacterProfile(
                character_id=c.character_id,
                name=c.name,
                actor_name=c.actor_name,
                aliases=names[1:4],
                search_names=names[:4],
                is_ambiguous_name=_looks_ambiguous(names, False),
                priority=idx,
                cast_order=c.cast_order,
                episode_count=c.episode_count,
                profile_url=c.profile_url,
            )
        )
    return profiles


class CharacterDiscoveryService:
    """Produces validated character & duo intelligence plans with graceful Gemini fallback."""

    def __init__(self, settings: Settings, gemini: GeminiProvider | None = None) -> None:
        self.settings = settings
        self.gemini = gemini or GeminiProvider(settings)

    def close(self) -> None:
        close_fn = getattr(self.gemini, "close", None)
        if callable(close_fn):
            close_fn()

    async def build_plan(self, media: TmdbMediaDetails | None) -> IntelligencePlan:
        if media is None:
            return IntelligencePlan(
                analysis_source="keyword_only",
                gemini_status="skipped",
                warnings=["No resolved TMDB title; skipping character and duo discovery."],
            )

        raw_output, g_status, g_msg = await self.gemini.analyze_media(media)
        used_model = getattr(self.gemini, "last_used_model", None) or self.settings.gemini_model
        attempts = getattr(self.gemini, "last_attempt_count", 0) or (
            1 if self.gemini.is_configured() and media.characters else 0
        )
        if raw_output is not None and g_status == PlatformStatus.SUCCESS:
            chars, pairs, val_warnings = validate_gemini_analysis(media, raw_output, self.settings)
            series_abbrevs = extract_series_abbreviations(raw_output, media)
            if chars:
                return IntelligencePlan(
                    analysis_source="tmdb_gemini",
                    gemini_status=g_status.value,
                    gemini_model=used_model,
                    gemini_requests=attempts,
                    characters=chars,
                    pairs=pairs,
                    series_abbreviations=series_abbrevs,
                    warnings=val_warnings,
                )

        # Fallback: factual TMDB characters, NO invented pairs
        fallback_chars = build_tmdb_fallback_characters(media, self.settings.gemini_max_characters)
        warnings = []
        if g_msg:
            warnings.append(f"Gemini unavailable ({g_msg}); using TMDB cast fallback without duo pairs.")
        else:
            warnings.append("Using TMDB cast fallback; intelligent duo recommendations are temporarily unavailable.")
        return IntelligencePlan(
            analysis_source="tmdb_fallback",
            gemini_status=g_status.value,
            gemini_model=self.settings.gemini_model if self.gemini.is_configured() else None,
            gemini_requests=attempts,
            characters=fallback_chars,
            pairs=[],
            warnings=warnings,
        )
