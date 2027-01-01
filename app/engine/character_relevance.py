"""Context-aware relevance filtering for character and character-duo scenepacks."""

import re

from app.engine.normalizer import build_hashtag_slug, normalize_for_matching
from app.engine.relevance import (
    COMPLETED_EDIT_PATTERNS,
    HARD_NEGATIVE_PHRASES,
    POSITIVE_EDIT_ALLOWLIST_RE,
    STRONG_SCENEPACK_PHRASES,
    SUPPORTING_SCENEPACK_PHRASES,
    RelevanceAssessment,
)
from app.engine.search_planner import extract_title_variants
from app.models import InstagramResult, YouTubeResult
from app.models_v2 import CharacterPairProfile, CharacterProfile, TmdbMediaDetails

CITY_TRAVEL_NEGATIVE_PHRASES: tuple[str, ...] = (
    "travel vlog",
    "travel guide",
    "walking tour",
    "city tour",
    "tourist",
    "tourism",
    "street food",
    "japan",
    "germany",
    "brazil",
    "kenya",
    "finland",
    "sweden",
    "portugal",
    "denver colorado",
    "colorado",
    "drone footage",
    "aerial view",
    "real estate",
    "hotel tour",
    "airport",
    "weather",
    "vlog",
)


def _phrase_in_text(phrase_norm: str, text_norm: str) -> bool:
    if not phrase_norm or not text_norm:
        return False
    if re.search(rf"(?<!\w){re.escape(phrase_norm)}(?!\w)", text_norm):
        return True
    slug = re.sub(r"\s+", "", phrase_norm)
    if len(slug) >= 4 and slug in re.sub(r"\s+", "", text_norm):
        return True
    return False


def _match_character_variants(
    names: list[str],
    primary_norm: str,
    secondary_norm: str,
) -> tuple[bool, bool, str | None]:
    """Return (matched_primary, matched_any, matched_name)."""
    for name in names:
        n_norm = normalize_for_matching(name)
        if not n_norm:
            continue
        if _phrase_in_text(n_norm, primary_norm):
            return True, True, name
        if _phrase_in_text(n_norm, secondary_norm):
            return False, True, name
    return False, False, None


def _match_franchise_context(
    title_variants: list[str],
    combined_norm: str,
    actor_name: str | None = None,
) -> tuple[bool, bool]:
    """Return (title_matched, actor_matched). Actor alone is never sufficient."""
    title_matched = False
    for tv in title_variants:
        t_norm = normalize_for_matching(tv)
        if _phrase_in_text(t_norm, combined_norm):
            title_matched = True
            break
    actor_matched = False
    if actor_name:
        a_norm = normalize_for_matching(actor_name)
        if a_norm and _phrase_in_text(a_norm, combined_norm):
            actor_matched = True
    return title_matched, actor_matched


def _score_scenepack_signals(
    primary_text: str,
    combined_text: str,
    *,
    extra_bonus: float = 0.0,
) -> tuple[float, float, list[str]]:
    """Shared deterministic scenepack positive/negative indicator evaluation."""
    primary_norm = normalize_for_matching(primary_text)
    combined_norm = normalize_for_matching(combined_text)
    reasons: list[str] = []

    scenepack_score = 0.0
    strong_hits = [
        p for p in STRONG_SCENEPACK_PHRASES if re.search(rf"{re.escape(p)}(?!\w)", combined_norm)
    ]
    primary_strong = [
        p for p in STRONG_SCENEPACK_PHRASES if re.search(rf"{re.escape(p)}(?!\w)", primary_norm)
    ]
    if primary_strong:
        scenepack_score += 4.5
        reasons.append(f"Scenepack indicator in title/caption: {primary_strong[0]}")
    elif strong_hits:
        scenepack_score += 3.5
        reasons.append(f"Scenepack indicator: {strong_hits[0]}")

    support_hits = [p for p in SUPPORTING_SCENEPACK_PHRASES if p in combined_norm]
    if re.search(r"\b\d+(?:[.,]\d+)?\s*(?:gb|mb)\b", combined_norm):
        support_hits.append("file size")
    if support_hits:
        scenepack_score += min(2.0, 0.7 * len(support_hits))
        reasons.append(f"Supporting indicators: {', '.join(support_hits[:3])}")

    if extra_bonus > 0:
        scenepack_score += extra_bonus

    negative_penalty = 0.0
    hard_neg = [
        p
        for p in HARD_NEGATIVE_PHRASES
        if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", combined_norm)
    ]
    if hard_neg:
        in_primary = any(
            re.search(rf"(?<!\w){re.escape(p)}(?!\w)", primary_norm) for p in hard_neg
        )
        negative_penalty += 6.5 if in_primary else 4.5
        reasons.append(f"Negative indicator: {hard_neg[0]}")

    travel_neg = [
        p
        for p in CITY_TRAVEL_NEGATIVE_PHRASES
        if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", combined_norm)
    ]
    if travel_neg and not primary_strong:
        negative_penalty += 7.0
        reasons.append(f"City/travel non-scenepack indicator: {travel_neg[0]}")

    masked_primary = POSITIVE_EDIT_ALLOWLIST_RE.sub(" ", primary_text or "")
    masked_norm = normalize_for_matching(masked_primary)
    if not primary_strong and not strong_hits:
        for pat in COMPLETED_EDIT_PATTERNS:
            if pat.search(masked_norm):
                negative_penalty += 4.5
                reasons.append("Likely completed fan edit without scenepack indicator")
                break
    elif COMPLETED_EDIT_PATTERNS[0].search(masked_norm) and not primary_strong:
        negative_penalty += 2.5
        reasons.append("Contains fan-edit phrasing without primary scenepack keyword")

    return scenepack_score, negative_penalty, reasons


def assess_character_candidate(
    *,
    character: CharacterProfile,
    title_variants: list[str],
    primary_text: str,
    secondary_text: str = "",
    hashtag_text: str = "",
    extra_positive_bonus: float = 0.0,
) -> RelevanceAssessment:
    """Assess whether a candidate is a genuine scenepack for this specific character."""
    primary_norm = normalize_for_matching(primary_text)
    secondary_norm = normalize_for_matching(secondary_text)
    combined_norm = normalize_for_matching(f"{primary_text} {secondary_text} {hashtag_text}")

    names = list(dict.fromkeys([character.name, *character.search_names, *character.aliases]))
    in_primary, in_any, matched_name = _match_character_variants(
        names, primary_norm, f"{secondary_norm} {normalize_for_matching(hashtag_text)}"
    )
    if not in_any:
        return RelevanceAssessment(
            is_relevant=False,
            score=0.0,
            reasons=[f"Character '{character.name}' not found in metadata"],
        )

    title_matched, actor_matched = _match_franchise_context(
        title_variants, combined_norm, character.actor_name
    )

    # Ambiguous single-word / city / common names MUST have franchise title context
    if character.is_ambiguous_name and not title_matched:
        return RelevanceAssessment(
            is_relevant=False,
            score=1.5,
            reasons=[
                f"Ambiguous character name '{matched_name}' lacks movie/series context"
            ],
        )

    # Require character name/alias in primary title/source_title or hashtag so general
    # packs and other characters' packs that merely list character hashtags in descriptions
    # are never misclassified as dedicated character scenepacks.
    if not in_primary:
        return RelevanceAssessment(
            is_relevant=False,
            score=1.5,
            reasons=[f"Character '{matched_name}' only in secondary description text, not title"],
        )

    scenepack_score, neg_penalty, reasons = _score_scenepack_signals(
        primary_text,
        f"{primary_text} {secondary_text} {hashtag_text}",
        extra_bonus=extra_positive_bonus,
    )

    char_score = 5.5 if in_primary else 3.5
    if title_matched:
        char_score += 2.5
        reasons.insert(0, f"Matched character '{matched_name}' with franchise context")
    else:
        reasons.insert(0, f"Matched distinctive character '{matched_name}'")
    if actor_matched and title_matched:
        char_score += 0.5

    total_score = round(char_score + scenepack_score - neg_penalty, 2)
    is_relevant = (
        total_score >= 6.0
        and scenepack_score >= 2.0
        and neg_penalty < 6.0
    )
    return RelevanceAssessment(is_relevant=is_relevant, score=total_score, reasons=reasons)


def assess_duo_candidate(
    *,
    pair: CharacterPairProfile,
    all_characters: list[CharacterProfile],
    title_variants: list[str],
    primary_text: str,
    secondary_text: str = "",
    hashtag_text: str = "",
    extra_positive_bonus: float = 0.0,
) -> RelevanceAssessment:
    """Assess whether a candidate contains credible evidence for BOTH characters in a pair."""
    primary_norm = normalize_for_matching(primary_text)
    secondary_norm = normalize_for_matching(f"{secondary_text} {hashtag_text}")
    combined_norm = normalize_for_matching(f"{primary_text} {secondary_text} {hashtag_text}")

    by_id = {c.character_id: c for c in all_characters}
    prof_a = by_id.get(pair.character_a_id)
    prof_b = by_id.get(pair.character_b_id)

    names_a = (
        list(dict.fromkeys([prof_a.name, *prof_a.search_names, *prof_a.aliases]))
        if prof_a
        else [pair.character_a_name]
    )
    names_b = (
        list(dict.fromkeys([prof_b.name, *prof_b.search_names, *prof_b.aliases]))
        if prof_b
        else [pair.character_b_name]
    )

    a_primary, a_any, matched_a = _match_character_variants(names_a, primary_norm, secondary_norm)
    b_primary, b_any, matched_b = _match_character_variants(names_b, primary_norm, secondary_norm)

    # Also check validated pair aliases if they name both characters together or a distinctive fandom ship name
    matched_alias: str | None = None
    distinctive_alias_hit = False
    for pa in pair.pair_aliases:
        pa_norm = normalize_for_matching(pa)
        if pa_norm and _phrase_in_text(pa_norm, primary_norm):
            matched_alias = pa
            tokens = pa_norm.split()
            if len(tokens) == 1 and len(pa_norm) >= 5:
                distinctive_alias_hit = True
            break
    alias_hit = matched_alias is not None

    # Require BOTH characters (or validated duo alias) in primary title/source_title so
    # solo character packs mentioning the second character only in description links/tags
    # are never misclassified as genuine duo scenepacks.
    if not ((a_primary and b_primary) or alias_hit):
        return RelevanceAssessment(
            is_relevant=False,
            score=1.0,
            reasons=[
                f"Requires primary title evidence for both '{pair.character_a_name}' and '{pair.character_b_name}'"
            ],
        )

    title_matched, _ = _match_franchise_context(title_variants, combined_norm)
    either_ambiguous = (prof_a.is_ambiguous_name if prof_a else True) or (
        prof_b.is_ambiguous_name if prof_b else True
    )
    if (
        either_ambiguous
        and not title_matched
        and not (a_primary and b_primary)
        and not distinctive_alias_hit
    ):
        return RelevanceAssessment(
            is_relevant=False,
            score=2.0,
            reasons=["Ambiguous character pair lacks franchise context or primary co-mention"],
        )

    scenepack_score, neg_penalty, reasons = _score_scenepack_signals(
        primary_text,
        f"{primary_text} {secondary_text} {hashtag_text}",
        extra_bonus=extra_positive_bonus,
    )

    pair_score = 7.0 if (a_primary and b_primary) or alias_hit else 5.0
    if title_matched:
        pair_score += 2.0
    if matched_alias and not (a_primary and b_primary):
        reasons.insert(0, f"Matched validated pairing alias '{matched_alias}'")
    else:
        reasons.insert(
            0,
            f"Matched both '{matched_a or pair.character_a_name}' and '{matched_b or pair.character_b_name}'",
        )

    total_score = round(pair_score + scenepack_score - neg_penalty, 2)
    is_relevant = (
        total_score >= 7.0
        and scenepack_score >= 2.0
        and neg_penalty < 6.0
    )
    return RelevanceAssessment(is_relevant=is_relevant, score=total_score, reasons=reasons)


def filter_character_youtube_results(
    results: list[YouTubeResult],
    character: CharacterProfile,
    media: TmdbMediaDetails | None,
    fallback_title: str,
    series_abbreviations: list[str] | None = None,
) -> list[YouTubeResult]:
    title_variants = extract_title_variants(fallback_title, media, series_abbreviations)
    filtered: list[YouTubeResult] = []
    for item in results:
        assessment = assess_character_candidate(
            character=character,
            title_variants=title_variants,
            primary_text=item.title,
            secondary_text=item.description or "",
        )
        if assessment.is_relevant:
            filtered.append(
                item.model_copy(
                    update={
                        "relevance_score": assessment.score,
                        "match_reasons": assessment.reasons,
                    }
                )
            )
    return filtered


def filter_character_instagram_results(
    results: list[InstagramResult],
    character: CharacterProfile,
    media: TmdbMediaDetails | None,
    fallback_title: str,
    series_abbreviations: list[str] | None = None,
) -> list[InstagramResult]:
    title_variants = extract_title_variants(fallback_title, media, series_abbreviations)
    filtered: list[InstagramResult] = []
    for item in results:
        hashtag_text = item.matched_hashtag or ""
        extra_bonus = (
            2.0
            if hashtag_text
            and any(kw in hashtag_text.lower() for kw in ("scenepack", "scenes", "clips", "twixtor"))
            else 0.0
        )
        # Preserve V1 anti-snippet-pollution guard: evaluate source_title only when present;
        # never feed potentially polluted Google snippets (item.caption) into secondary_text.
        primary_text = item.source_title or item.caption or ""
        secondary_text = ""
        assessment = assess_character_candidate(
            character=character,
            title_variants=title_variants,
            primary_text=primary_text,
            secondary_text=secondary_text,
            hashtag_text=hashtag_text,
            extra_positive_bonus=extra_bonus,
        )
        if assessment.is_relevant:
            filtered.append(
                item.model_copy(
                    update={
                        "relevance_score": assessment.score,
                        "match_reasons": assessment.reasons,
                    }
                )
            )
    return filtered


def filter_duo_youtube_results(
    results: list[YouTubeResult],
    pair: CharacterPairProfile,
    all_characters: list[CharacterProfile],
    media: TmdbMediaDetails | None,
    fallback_title: str,
    series_abbreviations: list[str] | None = None,
) -> list[YouTubeResult]:
    title_variants = extract_title_variants(fallback_title, media, series_abbreviations)
    filtered: list[YouTubeResult] = []
    for item in results:
        assessment = assess_duo_candidate(
            pair=pair,
            all_characters=all_characters,
            title_variants=title_variants,
            primary_text=item.title,
            secondary_text=item.description or "",
        )
        if assessment.is_relevant:
            filtered.append(
                item.model_copy(
                    update={
                        "relevance_score": assessment.score,
                        "match_reasons": assessment.reasons,
                    }
                )
            )
    return filtered


def filter_duo_instagram_results(
    results: list[InstagramResult],
    pair: CharacterPairProfile,
    all_characters: list[CharacterProfile],
    media: TmdbMediaDetails | None,
    fallback_title: str,
    series_abbreviations: list[str] | None = None,
) -> list[InstagramResult]:
    title_variants = extract_title_variants(fallback_title, media, series_abbreviations)
    filtered: list[InstagramResult] = []
    for item in results:
        hashtag_text = item.matched_hashtag or ""
        extra_bonus = (
            2.0
            if hashtag_text
            and any(kw in hashtag_text.lower() for kw in ("scenepack", "scenes", "clips", "twixtor"))
            else 0.0
        )
        # Preserve V1 anti-snippet-pollution guard: never feed potentially polluted snippets
        # (item.caption) as secondary evidence for a second character when source_title is present.
        primary_text = item.source_title or item.caption or ""
        secondary_text = ""
        assessment = assess_duo_candidate(
            pair=pair,
            all_characters=all_characters,
            title_variants=title_variants,
            primary_text=primary_text,
            secondary_text=secondary_text,
            hashtag_text=hashtag_text,
            extra_positive_bonus=extra_bonus,
        )
        if assessment.is_relevant:
            filtered.append(
                item.model_copy(
                    update={
                        "relevance_score": assessment.score,
                        "match_reasons": assessment.reasons,
                    }
                )
            )
    return filtered
