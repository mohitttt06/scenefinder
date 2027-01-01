"""Dynamic search planning and query generation for general, character, and duo sections."""

import re

from app.engine.normalizer import build_hashtag_slug, normalize_for_matching
from app.engine.query_generator import GeneratedQueries, generate_queries
from app.models_v2 import CharacterPairProfile, CharacterProfile, TmdbMediaDetails

LATIN_TEXT_RE = re.compile(r"^[A-Za-z0-9\s:'\",.&!?()\-/]+$")


def extract_title_variants(
    fallback_query: str,
    media: TmdbMediaDetails | None,
    series_abbreviations: list[str] | None = None,
) -> list[str]:
    """Return clean title variants including original/alt titles and Gemini abbreviations."""
    if media is None:
        candidates = [fallback_query]
    else:
        candidates = [media.title]
        if media.original_title and LATIN_TEXT_RE.match(media.original_title):
            candidates.append(media.original_title)
        for alt in media.alternative_titles:
            if LATIN_TEXT_RE.match(alt) and len(alt) >= 3:
                candidates.append(alt)

    for abbr in series_abbreviations or []:
        if abbr and LATIN_TEXT_RE.match(abbr) and len(abbr.strip()) >= 2:
            candidates.append(abbr.strip())

    seen: set[str] = set()
    unique: list[str] = []
    for c in candidates:
        norm = normalize_for_matching(c)
        if norm and norm not in seen:
            seen.add(norm)
            unique.append(c.strip())
    return unique[:5] or [fallback_query]


def _pick_concise_character_name(character: CharacterProfile) -> str:
    """Select concise editor-friendly name (e.g. 'Damon' from 'Damon Salvatore') when validated."""
    full_name = character.name.strip()
    full_norm = normalize_for_matching(full_name)
    for cand in [*character.search_names, *character.aliases]:
        c = cand.strip()
        c_norm = normalize_for_matching(c)
        if not c_norm or len(c_norm) < 3:
            continue
        if len(c_norm) < len(full_norm):
            return c
    if len(full_name.split()) >= 2 and len(full_name.split()[0]) >= 3:
        return full_name.split()[0]
    return full_name


def _extract_ship_aliases(
    pair: CharacterPairProfile,
    short_a: str,
    short_b: str,
) -> list[str]:
    """Return distinctive single/portmanteau fandom pairing names first (e.g. 'Delena')."""
    a_norm = normalize_for_matching(short_a)
    b_norm = normalize_for_matching(short_b)
    portmanteaus: list[str] = []
    other_aliases: list[str] = []
    for pa in pair.pair_aliases:
        cleaned = pa.strip()
        pa_norm = normalize_for_matching(cleaned)
        if not pa_norm or len(pa_norm) < 4:
            continue
        if len(pa_norm.split()) == 1 and pa_norm not in (a_norm, b_norm):
            portmanteaus.append(cleaned)
        else:
            other_aliases.append(cleaned)
    return [*portmanteaus, *other_aliases]


def build_general_queries_v2(
    raw_query: str,
    media: TmdbMediaDetails | None,
    *,
    series_abbreviations: list[str] | None = None,
    youtube_limit: int = 2,
    instagram_web_limit: int = 3,
) -> GeneratedQueries:
    """Extend V1 general queries with verified alternative/original titles and abbreviations."""
    base = generate_queries(
        raw_query,
        youtube_limit=youtube_limit,
        instagram_web_limit=instagram_web_limit,
    )
    if media is None and not series_abbreviations:
        return base

    variants = extract_title_variants(base.normalized_query, media, series_abbreviations)
    yt_queries = list(base.youtube_queries)

    extra_terms = [
        v
        for v in variants[1:]
        if normalize_for_matching(v) != normalize_for_matching(base.normalized_query)
    ]
    if extra_terms and youtube_limit >= 2:
        alt_yt = f"{extra_terms[0]} scenepack"
        if alt_yt.casefold() not in {q.casefold() for q in yt_queries}:
            if len(yt_queries) < youtube_limit:
                yt_queries.append(alt_yt)
            else:
                yt_queries = [yt_queries[0], alt_yt]

    ig_queries = list(base.instagram_web_queries)
    if series_abbreviations and instagram_web_limit >= 2:
        abbr = series_abbreviations[0].strip()
        abbr_ig = f'site:instagram.com intitle:"{abbr}" (intitle:scenepack OR intitle:"scene pack")'
        if abbr_ig.casefold() not in {q.casefold() for q in ig_queries}:
            if len(ig_queries) < instagram_web_limit:
                ig_queries.append(abbr_ig)

    return GeneratedQueries(
        raw_query=base.raw_query,
        normalized_query=base.normalized_query,
        hashtag_slug=base.hashtag_slug,
        youtube_queries=yt_queries[: max(1, youtube_limit)],
        instagram_hashtags=base.instagram_hashtags,
        instagram_web_queries=_dedupe_preserve(ig_queries)[: max(1, instagram_web_limit)],
    )


def build_character_queries(
    character: CharacterProfile,
    media: TmdbMediaDetails | None,
    fallback_title: str,
    *,
    series_abbreviations: list[str] | None = None,
    youtube_limit: int = 2,
    instagram_web_limit: int = 2,
) -> GeneratedQueries:
    """Build ordered adaptive YouTube and intitle-protected Instagram character queries."""
    titles = extract_title_variants(fallback_title, media, series_abbreviations)
    primary_title = titles[0]
    alt_title = (
        titles[1]
        if len(titles) > 1
        and normalize_for_matching(titles[1]) != normalize_for_matching(primary_title)
        else None
    )
    abbrev = next((a.strip() for a in (series_abbreviations or []) if a.strip()), None)

    char_name = character.name.strip()
    concise_name = _pick_concise_character_name(character)
    char_slug = build_hashtag_slug(char_name)
    concise_slug = build_hashtag_slug(concise_name)
    title_slug = build_hashtag_slug(primary_title)

    # Strongest YouTube query first, then concise nickname + series/abbreviation variations
    yt_candidates: list[str] = []
    if not character.is_ambiguous_name and len(char_name.split()) >= 2:
        yt_candidates.append(f"{char_name} {abbrev or primary_title} scenepack")
        yt_candidates.append(f"{char_name} scenepack")
    else:
        yt_candidates.append(f"{char_name} {primary_title} scenepack")

    if concise_name.casefold() != char_name.casefold():
        yt_candidates.append(f"{concise_name} {abbrev or primary_title} scenepack")
        if abbrev and abbrev != primary_title:
            yt_candidates.append(f"{concise_name} {primary_title} scene pack")
    elif abbrev:
        yt_candidates.append(f"{char_name} {abbrev} scenepack")

    if alt_title and alt_title != abbrev:
        yt_candidates.append(f"{char_name} {alt_title} scene pack")
    yt_candidates.append(f"{concise_name} {primary_title} clips for editing")

    # Instagram: preserve strict intitle protections on character identity + source_title filtering.
    # For single ambiguous words (e.g. "Tokyo"), pair with intitle series context;
    # for distinctive full names (2+ tokens), allow series context in body/tags so creator
    # packs titled e.g. "Stefan Salvatore S1-2 Scenepack" are discovered.
    ig_candidates: list[str] = []
    is_single_word_char = len(char_name.split()) == 1
    if is_single_word_char:
        ig_candidates.append(
            f'site:instagram.com intitle:"{char_name}" intitle:"{primary_title}" (intitle:scenepack OR intitle:"scene pack")'
        )
        if abbrev:
            ig_candidates.append(
                f'site:instagram.com intitle:"{concise_name}" intitle:"{abbrev}" (intitle:scenepack OR intitle:"scene pack")'
            )
        if alt_title and alt_title != abbrev:
            ig_candidates.append(
                f'site:instagram.com intitle:"{char_name}" intitle:"{alt_title}" (intitle:scenepack OR intitle:"scene pack")'
            )
        ig_candidates.append(
            f'site:instagram.com/reel/ intitle:"{char_name}" intitle:"{primary_title}" (intitle:scenepack OR intitle:"scene pack")'
        )
    else:
        ig_candidates.append(
            f'site:instagram.com intitle:"{char_name}" (intitle:scenepack OR intitle:"scene pack")'
        )
        if concise_name.casefold() != char_name.casefold():
            ig_candidates.append(
                f'site:instagram.com intitle:"{concise_name}" intitle:"{abbrev or primary_title}" ("scenepack" OR "scene pack" OR "all scenes" OR "all seasons" OR "logoless")'
            )
        ig_candidates.append(
            f'site:instagram.com intitle:"{char_name}" ("all scenes" OR "all seasons" OR "logoless" OR "no bg noise" OR "twixtor")'
        )

    hashtags: list[str] = [*character.hashtags]
    if char_slug:
        hashtags.append(f"#{char_slug}scenepack")
    if concise_slug and concise_slug != char_slug:
        hashtags.append(f"#{concise_slug}scenepack")
    if char_slug and title_slug:
        hashtags.append(f"#{char_slug}{title_slug}scenepack")

    return GeneratedQueries(
        raw_query=f"{char_name} {primary_title}",
        normalized_query=f"{char_name} {primary_title}",
        hashtag_slug=char_slug or title_slug,
        youtube_queries=_dedupe_preserve(yt_candidates)[: max(1, youtube_limit)],
        instagram_hashtags=_dedupe_preserve(hashtags)[:4],
        instagram_web_queries=_dedupe_preserve(ig_candidates)[: max(1, instagram_web_limit)],
    )


def build_duo_queries(
    pair: CharacterPairProfile,
    media: TmdbMediaDetails | None,
    fallback_title: str,
    *,
    all_characters: list[CharacterProfile] | None = None,
    series_abbreviations: list[str] | None = None,
    youtube_limit: int = 2,
    instagram_web_limit: int = 2,
) -> GeneratedQueries:
    """Build ordered adaptive duo queries leveraging fandom pairing names, nicknames, and abbreviations."""
    titles = extract_title_variants(fallback_title, media, series_abbreviations)
    primary_title = titles[0]
    abbrev = next((a.strip() for a in (series_abbreviations or []) if a.strip()), None)

    by_id = {c.character_id: c for c in (all_characters or [])}
    prof_a = by_id.get(pair.character_a_id)
    prof_b = by_id.get(pair.character_b_id)

    name_a = pair.character_a_name.strip()
    name_b = pair.character_b_name.strip()
    short_a = _pick_concise_character_name(prof_a) if prof_a else name_a
    short_b = _pick_concise_character_name(prof_b) if prof_b else name_b

    ship_aliases = _extract_ship_aliases(pair, short_a, short_b)
    distinct_ship = next(
        (
            sa
            for sa in ship_aliases
            if len(normalize_for_matching(sa).split()) == 1
            and len(normalize_for_matching(sa)) >= 5
        ),
        None,
    )

    yt_candidates: list[str] = []
    if distinct_ship:
        # Fandom ship name (e.g. 'Delena scenepack') is the highest-recall editor query
        yt_candidates.append(f"{distinct_ship} scenepack")
        yt_candidates.append(f"{short_a} and {short_b} {abbrev or primary_title} scenepack")
        if abbrev:
            yt_candidates.append(f"{distinct_ship} {abbrev} scene pack")
    else:
        context_term = abbrev or primary_title
        yt_candidates.append(f"{short_a} and {short_b} {context_term} scenepack")
        yt_candidates.append(f"{short_a} {short_b} {primary_title} scene pack")

    if (short_a, short_b) != (name_a, name_b):
        yt_candidates.append(f"{name_a} {name_b} {primary_title} scenepack")
    yt_candidates.append(f"{short_a} and {short_b} clips for edits")

    ig_candidates: list[str] = []
    if distinct_ship:
        ship_slug = build_hashtag_slug(distinct_ship)
        ig_candidates.append(
            f'site:instagram.com intitle:"{distinct_ship}" (intitle:scenepack OR intitle:"scene pack")'
        )
        if ship_slug:
            ig_candidates.append(
                f'site:instagram.com "#{ship_slug}" ("scenepack" OR "scene pack" OR "all scenes" OR "all seasons" OR "logoless")'
            )
    ig_candidates.append(
        f'site:instagram.com intitle:"{short_a}" intitle:"{short_b}" ("scenepack" OR "scene pack" OR "all scenes" OR "logoless")'
    )
    if abbrev:
        ig_candidates.append(
            f'site:instagram.com intitle:"{short_a}" intitle:"{short_b}" intitle:"{abbrev}" ("scenepack" OR "scene pack" OR "scenes")'
        )
    elif (short_a, short_b) != (name_a, name_b):
        ig_candidates.append(
            f'site:instagram.com intitle:"{name_a}" intitle:"{name_b}" ("scenepack" OR "scene pack" OR "all scenes")'
        )

    slug_a = build_hashtag_slug(short_a)
    slug_b = build_hashtag_slug(short_b)
    hashtags: list[str] = [*pair.hashtags]
    if distinct_ship:
        ship_slug = build_hashtag_slug(distinct_ship)
        if ship_slug:
            hashtags.append(f"#{ship_slug}scenepack")
            hashtags.append(f"#{ship_slug}")
    if slug_a and slug_b:
        hashtags.append(f"#{slug_a}{slug_b}scenepack")

    return GeneratedQueries(
        raw_query=f"{short_a} {short_b} {primary_title}",
        normalized_query=f"{short_a} {short_b} {primary_title}",
        hashtag_slug=build_hashtag_slug(distinct_ship) if distinct_ship else f"{slug_a}{slug_b}",
        youtube_queries=_dedupe_preserve(yt_candidates)[: max(1, youtube_limit)],
        instagram_hashtags=_dedupe_preserve(hashtags)[:4],
        instagram_web_queries=_dedupe_preserve(ig_candidates)[: max(1, instagram_web_limit)],
    )


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.strip().casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(item.strip())
    return out
