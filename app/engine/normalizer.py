"""Input normalization, URL validation, canonicalization, and duration parsing."""

import re
import unicodedata
from typing import Literal
from urllib.parse import parse_qs, urlparse

MAX_QUERY_LENGTH = 120

YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}

INSTAGRAM_HOSTS = {
    "instagram.com",
    "www.instagram.com",
    "m.instagram.com",
}

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
INSTAGRAM_DIRECT_PATH_RE = re.compile(
    r"^/(?P<kind>p|reel|reels)/(?P<shortcode>[A-Za-z0-9_-]{5,32})/?$"
)
INSTAGRAM_USER_PATH_RE = re.compile(
    r"^/[A-Za-z0-9_.]{1,30}/(?P<kind>p|reel|reels)/(?P<shortcode>[A-Za-z0-9_-]{5,32})/?$"
)
ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def normalize_user_query(raw_query: str) -> str:
    """Normalize whitespace and Unicode in user query, enforcing non-empty bounded length."""
    if not isinstance(raw_query, str):
        raise ValueError("Query must be a string.")
    normalized = unicodedata.normalize("NFKC", raw_query)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        raise ValueError("Search query cannot be empty.")
    if len(normalized) > MAX_QUERY_LENGTH:
        raise ValueError(f"Search query exceeds maximum length of {MAX_QUERY_LENGTH} characters.")
    return normalized


def _strip_latin_accents(text: str) -> str:
    """Strip diacritics from Latin characters while keeping Hangul/CJK/other scripts composed."""
    out: list[str] = []
    for ch in text:
        if ord(ch) < 0x0300 or ("\u00c0" <= ch <= "\u024f"):
            decomposed = unicodedata.normalize("NFKD", ch)
            out.append("".join(c for c in decomposed if not unicodedata.combining(c)))
        else:
            out.append(ch)
    return unicodedata.normalize("NFC", "".join(out))


def normalize_for_matching(text: str) -> str:
    """Lowercase text, strip accents on Latin letters, and collapse punctuation to spaces."""
    if not text:
        return ""
    stripped = _strip_latin_accents(unicodedata.normalize("NFC", text)).lower()
    # Replace punctuation/symbols with space so apostrophes/hyphens match cleanly
    cleaned = re.sub(r"[^\w\s]", " ", stripped, flags=re.UNICODE)
    cleaned = re.sub(r"_+", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def build_hashtag_slug(title: str) -> str:
    """Convert a movie/series title into a compact hashtag base preserving Unicode word chars."""
    no_marks = _strip_latin_accents(unicodedata.normalize("NFC", title))
    # Keep letters and digits only (strip spaces, punctuation, apostrophes, hyphens)
    slug = "".join(
        ch.lower()
        for ch in no_marks
        if ch.isalnum()
    )
    return slug


def validate_and_normalize_youtube_url(url_or_id: str) -> tuple[str, str] | None:
    """Validate a YouTube video URL or 11-char ID and return (video_id, canonical_url)."""
    if not url_or_id or not isinstance(url_or_id, str):
        return None
    candidate = url_or_id.strip()
    if YOUTUBE_ID_RE.match(candidate):
        return candidate, f"https://www.youtube.com/watch?v={candidate}"

    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None

    if parsed.scheme not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower()
    if host not in YOUTUBE_HOSTS:
        return None

    video_id: str | None = None
    path = parsed.path or ""

    if host in {"youtu.be", "www.youtu.be"}:
        seg = path.strip("/").split("/")[0] if path.strip("/") else ""
        if YOUTUBE_ID_RE.match(seg):
            video_id = seg
    else:
        if path == "/watch":
            qs = parse_qs(parsed.query)
            v_vals = qs.get("v", [])
            if v_vals and YOUTUBE_ID_RE.match(v_vals[0]):
                video_id = v_vals[0]
        else:
            parts = [p for p in path.split("/") if p]
            if len(parts) >= 2 and parts[0] in {"shorts", "live", "embed", "v"}:
                if YOUTUBE_ID_RE.match(parts[1]):
                    video_id = parts[1]

    if not video_id:
        return None
    return video_id, f"https://www.youtube.com/watch?v={video_id}"


def validate_and_normalize_instagram_url(
    url: str,
) -> tuple[str, Literal["post", "reel"], str] | None:
    """Validate an Instagram post/reel permalink and strip tracking query params.

    Returns (shortcode, content_type, canonical_url) or None if invalid/not a post or reel.
    """
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None

    if parsed.scheme not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower()
    if host not in INSTAGRAM_HOSTS:
        return None

    path = parsed.path or ""
    match = INSTAGRAM_DIRECT_PATH_RE.match(path) or INSTAGRAM_USER_PATH_RE.match(path)
    if not match:
        return None

    kind_raw = match.group("kind")
    shortcode = match.group("shortcode")
    if kind_raw in {"reel", "reels"}:
        content_type: Literal["post", "reel"] = "reel"
        canonical_kind = "reel"
    else:
        content_type = "post"
        canonical_kind = "p"

    canonical_url = f"https://www.instagram.com/{canonical_kind}/{shortcode}/"
    return shortcode, content_type, canonical_url


def is_safe_http_url(url: str | None) -> bool:
    """Return True if url uses http or https scheme with a valid netloc."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def parse_iso8601_duration(duration_str: str | None) -> tuple[int | None, str | None]:
    """Parse YouTube ISO 8601 duration (e.g. PT4M13S) into (total_seconds, H:MM:SS or M:SS)."""
    if not duration_str or not isinstance(duration_str, str):
        return None, None
    match = ISO_DURATION_RE.match(duration_str.strip())
    if not match:
        return None, None

    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0) + days * 24
    minutes = int(match.group("minutes") or 0)
    seconds = int(match.group("seconds") or 0)

    total_seconds = hours * 3600 + minutes * 60 + seconds
    if total_seconds == 0 and duration_str.strip() not in {"PT0S", "P0D"}:
        return None, None

    if hours > 0:
        formatted = f"{hours}:{minutes:02d}:{seconds:02d}"
    else:
        formatted = f"{minutes}:{seconds:02d}"
    return total_seconds, formatted
