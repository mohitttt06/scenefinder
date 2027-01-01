"""Deterministic, transparent, rule-based relevance filtering for scenepacks."""

import re
from dataclasses import dataclass

from app.engine.normalizer import build_hashtag_slug, normalize_for_matching
from app.models import InstagramResult, YouTubeResult

STOPWORDS = frozenset({"the", "a", "an", "of", "and", "in", "on", "for", "to", "at", "by"})

STRONG_SCENEPACK_PHRASES: tuple[str, ...] = (
    "scenepack",
    "scene pack",
    "scenepacks",
    "scene packs",
    "clips for editing",
    "clips for edits",
    "scenes for editing",
    "scenes for edits",
    "raw clips",
    "editing footage",
    "clean clips",
    "logoless",
    "twixtor",
    "edit pack",
    "editing pack",
)

SUPPORTING_SCENEPACK_PHRASES: tuple[str, ...] = (
    "no watermark",
    "watermark free",
    "no subtitles",
    "no subs",
    "subless",
    "4k",
    "1080p",
    "2160p",
    "60fps",
    "24fps",
    "30fps",
    "23 976",
    "google drive",
    "drive link",
    "mega link",
    "mega nz",
    "terabox",
    "download link",
    "link in bio",
    "link in description",
    "all scenes",
    "all seasons",
    "my scenes",
    "no bg noise",
    "no background noise",
    "for intros",
    "for edits",
    "for edit",
    "for editing",
    "credit me",
    "give credits",
    "pls credit",
    "please credit",
    "no need to credit",
    "remux",
)

POSITIVE_EDIT_ALLOWLIST_RE = re.compile(
    r"\b(?:clips?\s+for\s+edits?|scenes?\s+for\s+edits?|scenepacks?\s+for\s+edits?|"
    r"edit\s+pack|editing\s+pack|editing\s+clips?|editing\s+footage|for\s+edits?|"
    r"for\s+editing)\b",
    re.IGNORECASE,
)

HARD_NEGATIVE_PHRASES: tuple[str, ...] = (
    "ending explained",
    "movie review",
    "series review",
    "season review",
    "episode review",
    "official trailer",
    "teaser trailer",
    "trailer reaction",
    "reacts to",
    "reacting to",
    "cast interview",
    "interview",
    "behind the scenes",
    "bloopers",
    "gag reel",
    "fan theory",
    "explained",
    "recap",
    "breakdown",
    "full movie",
    "full episode",
    "full episodes",
    "editing tutorial",
    "after effects tutorial",
    "premiere pro tutorial",
    "capcut tutorial",
    "how to edit",
    "music video",
    "lyric video",
    "official audio",
    "soundtrack",
)

COMPLETED_EDIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:fan\s+edit|my\s+edit|velocity\s+edit|tribute|amv|fmv)\b", re.IGNORECASE),
    re.compile(r"\b(?:edit|edits)\b", re.IGNORECASE),
)


@dataclass(frozen=True)
class RelevanceAssessment:
    """Detailed explanation of why a candidate passed or failed relevance filtering."""

    is_relevant: bool
    score: float
    reasons: list[str]


def _extract_query_tokens(normalized_query: str) -> list[str]:
    norm = normalize_for_matching(normalized_query)
    tokens = [t for t in norm.split() if t]
    significant = [t for t in tokens if t not in STOPWORDS]
    return significant if significant else tokens


def _evaluate_title_match(
    normalized_query: str,
    primary_text: str,
    secondary_text: str,
    hashtag_text: str = "",
) -> tuple[float, list[str]]:
    """Score how strongly the candidate matches the requested movie/series/character."""
    query_norm = normalize_for_matching(normalized_query)
    query_slug = build_hashtag_slug(normalized_query)
    tokens = _extract_query_tokens(normalized_query)

    primary_norm = normalize_for_matching(primary_text)
    secondary_norm = normalize_for_matching(secondary_text)
    combined_norm = f"{primary_norm} {secondary_norm}".strip()
    combined_compact = re.sub(r"\s+", "", combined_norm)
    hashtag_compact = re.sub(r"[^a-z0-9\w]", "", hashtag_text.lower())

    reasons: list[str] = []
    score = 0.0

    if not query_norm or not tokens:
        return 0.0, ["Empty query tokens"]

    # 1. Detect cross-title comparison / inspiration references (e.g. "Oppenheimer Scenepack (Inspired by Interstellar)")
    comparison_re = re.compile(
        rf"\b(?:like|inspired\s+by|similar\s+to|vs\.?|versus)\s+{re.escape(query_norm)}\b"
    )
    if comparison_re.search(primary_norm):
        return 0.5, ["Query appears only as a comparison/reference to another title"]

    # 2. Exact normalized phrase in primary title/caption
    if re.search(rf"(?<!\w){re.escape(query_norm)}(?!\w)", primary_norm):
        score += 6.0
        reasons.append("Exact query phrase match in title/caption")
    elif query_slug and len(query_slug) >= 4 and (
        query_slug in re.sub(r"\s+", "", primary_norm) or query_slug in hashtag_compact
    ):
        score += 5.5
        reasons.append("Compact title/hashtag slug match")
    elif re.search(rf"(?<!\w){re.escape(query_norm)}(?!\w)", secondary_norm):
        score += 3.5
        reasons.append("Exact query phrase match in description")
    elif query_slug and len(query_slug) >= 4 and query_slug in combined_compact:
        score += 3.0
        reasons.append("Compact slug match in description")
    else:
        # Token-level match check
        primary_tokens = set(primary_norm.split())
        combined_tokens = set(combined_norm.split())

        matched_primary = [
            t for t in tokens if t in primary_tokens or (len(t) >= 4 and t in primary_norm)
        ]
        matched_combined = [
            t for t in tokens if t in combined_tokens or (len(t) >= 4 and t in combined_norm)
        ]

        primary_ratio = len(matched_primary) / len(tokens)
        combined_ratio = len(matched_combined) / len(tokens)

        if primary_ratio >= 0.75:
            score += 4.5 * primary_ratio
            reasons.append(
                f"Matched {len(matched_primary)}/{len(tokens)} query tokens in title/caption"
            )
        elif combined_ratio >= 0.8 and len(matched_combined) == len(tokens):
            score += 2.8
            reasons.append(
                f"Matched all {len(tokens)} query tokens across title and description"
            )
        elif primary_ratio >= 0.5 and len(tokens) >= 2:
            score += 1.5
            reasons.append(
                f"Partial token match ({len(matched_primary)}/{len(tokens)}) in title/caption"
            )
        else:
            reasons.append("Weak or missing title match")

    return score, reasons


def assess_candidate(
    *,
    normalized_query: str,
    primary_text: str,
    secondary_text: str = "",
    hashtag_text: str = "",
    extra_positive_bonus: float = 0.0,
    min_score: float = 4.5,
) -> RelevanceAssessment:
    """Assess whether a candidate is a genuine scenepack for the requested title."""
    reasons: list[str] = []
    title_score, title_reasons = _evaluate_title_match(
        normalized_query, primary_text, secondary_text, hashtag_text
    )
    reasons.extend(title_reasons)

    # Reject immediately if there is no meaningful title match
    if title_score < 2.5:
        return RelevanceAssessment(is_relevant=False, score=round(title_score, 2), reasons=reasons)

    primary_norm = normalize_for_matching(primary_text)
    combined_norm = normalize_for_matching(f"{primary_text} {secondary_text} {hashtag_text}")

    scenepack_score = 0.0
    strong_hits = [
        p for p in STRONG_SCENEPACK_PHRASES if re.search(rf"{re.escape(p)}(?!\w)", combined_norm)
    ]
    primary_strong_hits = [
        p for p in STRONG_SCENEPACK_PHRASES if re.search(rf"{re.escape(p)}(?!\w)", primary_norm)
    ]

    if primary_strong_hits:
        scenepack_score += 4.5
        reasons.append(f"Strong scenepack indicator in title/caption: {primary_strong_hits[0]}")
    elif strong_hits:
        scenepack_score += 3.5
        reasons.append(f"Strong scenepack indicator: {strong_hits[0]}")

    support_hits = [p for p in SUPPORTING_SCENEPACK_PHRASES if p in combined_norm]
    if re.search(r"\b\d+(?:[.,]\d+)?\s*(?:gb|mb)\b", combined_norm):
        support_hits.append("file size")
    if support_hits:
        bonus = min(2.0, 0.7 * len(support_hits))
        scenepack_score += bonus
        reasons.append(f"Supporting indicators: {', '.join(support_hits[:3])}")

    if extra_positive_bonus > 0:
        scenepack_score += extra_positive_bonus
        reasons.append("Matched scenepack hashtag metadata")

    # Context-aware negative indicator evaluation
    negative_penalty = 0.0
    hard_neg_hits = [
        p
        for p in HARD_NEGATIVE_PHRASES
        if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", combined_norm)
    ]
    if hard_neg_hits:
        # Slightly stronger penalty if negative marker is in the primary title
        in_primary = any(
            re.search(rf"(?<!\w){re.escape(p)}(?!\w)", primary_norm) for p in hard_neg_hits
        )
        negative_penalty += 6.5 if in_primary else 4.5
        reasons.append(f"Negative content indicator: {hard_neg_hits[0]}")

    # Check for completed fan edits ONLY after removing legitimate positive edit phrases
    masked_primary = POSITIVE_EDIT_ALLOWLIST_RE.sub(" ", primary_text or "")
    masked_primary_norm = normalize_for_matching(masked_primary)
    if not primary_strong_hits and not strong_hits:
        for pat in COMPLETED_EDIT_PATTERNS:
            if pat.search(masked_primary_norm):
                negative_penalty += 4.5
                reasons.append("Likely completed fan edit without scenepack indicator")
                break
    elif COMPLETED_EDIT_PATTERNS[0].search(masked_primary_norm) and not primary_strong_hits:
        negative_penalty += 2.5
        reasons.append("Contains fan-edit/tribute phrasing without primary scenepack keyword")

    total_score = round(title_score + scenepack_score - negative_penalty, 2)
    has_scenepack_evidence = (scenepack_score >= 2.0)
    is_relevant = (
        total_score >= min_score
        and title_score >= 2.5
        and has_scenepack_evidence
        and negative_penalty < 6.0
    )
    return RelevanceAssessment(is_relevant=is_relevant, score=total_score, reasons=reasons)


def filter_youtube_results(
    results: list[YouTubeResult],
    normalized_query: str,
) -> list[YouTubeResult]:
    """Filter YouTube candidates and annotate each passing result with score and reasons."""
    filtered: list[YouTubeResult] = []
    for item in results:
        assessment = assess_candidate(
            normalized_query=normalized_query,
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


def filter_instagram_results(
    results: list[InstagramResult],
    normalized_query: str,
) -> list[InstagramResult]:
    """Filter Instagram candidates and annotate each passing result with score and reasons."""
    filtered: list[InstagramResult] = []
    for item in results:
        hashtag_text = item.matched_hashtag or ""
        extra_bonus = 0.0
        if hashtag_text and any(
            kw in hashtag_text.lower() for kw in ("scenepack", "scenes", "clips", "twixtor")
        ):
            extra_bonus = 2.0

        # Evaluate against authoritative source_title when present (prevents polluted search snippets)
        primary_text = item.source_title or item.caption or ""
        secondary_text = item.caption if (item.source_title and item.caption and item.caption != item.source_title) else ""
        assessment = assess_candidate(
            normalized_query=normalized_query,
            primary_text=primary_text,
            secondary_text=secondary_text or "",
            hashtag_text=hashtag_text,
            extra_positive_bonus=extra_bonus,
            min_score=4.0,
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
