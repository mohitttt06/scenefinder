# SceneFinder Live Test & Verification Report

**Test Date:** December 13, 2026  
**Environment:** Windows, Python 3.13.13 (`.venv`), FastAPI 0.168.0, HTTPX 0.29.0, Pytest 8.4.2  
**Configured Providers:** `youtube_data_api_v3` (`YOUTUBE_API_KEY`) + `serper` (`SERPER_API_KEY`)

---

## 1. Automated Unit, Mocked & Live Integration Tests

Command executed after final filtering/query refinements:
```powershell
d:\SCENEFINDER\.venv\Scripts\pytest.exe -v d:\SCENEFINDER\tests
```

Results observed: **23 passed, 0 skipped, 0 failed** (`10.38s`):
- **Unit tests (`tests/test_engine.py`, `tests/test_cache.py`):** **16/16 PASSED**
  - Query normalization, whitespace/Unicode handling (Latin accents & Hangul syllables), punctuation, season/year preservation, empty/oversized query rejection.
  - YouTube and Instagram URL validation, canonicalization, tracking param stripping, and rejection of `/explore/tags/`, `/popular/`, profile pages, and non-HTTP schemes.
  - ISO-8601 duration parsing and concatenated quality claims (`4k60fps`, `1080p`, `No Watermark`, `Twixtor`).
  - Context-aware relevance filtering (`clips for edits` accepted; reviews, trailers, tutorials, fan tributes, regular 4K movie clips, and cross-title comparisons rejected; pack posts with `all scenes` + `1080p`/`4K` + `Mega`/`Terabox` links accepted).
  - Deduplication by canonical ID (preserving distinct videos with identical titles) and ranking prioritization.
  - SQLite TTL expiration and non-caching of transient/credential errors.
- **Mocked integration tests (`tests/test_integration_mocked.py`):** **5/5 PASSED**
  - Concurrent YouTube + Instagram execution with `httpx.MockTransport` and second-call SQLite cache hit (`cached=True`).
  - Independent failure isolation (`429` rate limit, timeouts, malformed JSON, empty results, missing credentials).
  - FastAPI `/api/search`, `/api/health` (no secret leakage), HTTP 400 invalid query validation, and `/` HTML serving.
- **Live integration tests (`tests/test_live_integration.py`):** **2/2 PASSED**
  - `test_live_youtube_discovery` (`Interstellar`) -> PASSED
  - `test_live_instagram_discovery` (`Breaking Bad`) -> PASSED

---

## 2. Live Five-Title Retrieval Evaluation (Cache Bypassed)

Executed via `eval_live.py` bypassing cache (`2` YouTube `search.list` calls + `1` batched `videos.list` call, and `3` Serper calls per title):

| Query | YT Raw / Uniq / Filt | YT Time (ms) | YT Assessed Precision | IG Raw / Valid / Uniq / Filt | IG Time (ms) | IG Assessed Precision |
| :--- | :--- | ---: | :--- | :--- | ---: | :--- |
| **Interstellar** | 30 / 17 / 7 | 1081.8 | 7/7 (100%) | 12 / 12 / 10 / 8 | 2197.6 | 8/8 (100% relevant captions; 2 multi-movie/actress packs) |
| **Breaking Bad** | 30 / 17 / 8 | 795.9 | 8/8 (100%) | 29 / 27 / 25 / 21 (top 10 shown) | 1366.0 | 10/10 top (100%) |
| **Peaky Blinders** | 30 / 21 / 10 | 503.0 | 10/10 (100%) | 22 / 22 / 18 / 15 (top 10 shown) | 1666.4 | 8/10 top (80%; 2 cross-tagged by creator) |
| **Mr. Robot** | 30 / 18 / 6 | 2698.9 | 6/6 (100%) | 15 / 15 / 14 / 10 | 2224.6 | 7/10 (70%; 3 multi-fandom/crossover captions mentioning Mr. Robot) |
| **Fight Club** | 30 / 20 / 14 (top 10 shown) | 1051.7 | 10/10 top (100%) | 16 / 16 / 16 / 10 | 1156.4 | 9/10 (90%; 1 multi-movie reel mentioning Fight Club) |

---

## 3. Issues Discovered & Fixed During Live Testing

1. **Instagram False Hashtag Attribution (`app/providers/web_search.py`):**
   - *Issue:* When a broad web query (`site:instagram.com mrrobotscenepack`) returned loose Google hits without `#mrrobotscenepack` in the snippet, the fallback assigned `matched_hashtag` from the query string, letting unrelated robotics/boxing/news reels pass filtering.
   - *Fix:* Removed query-based `matched_hashtag` attribution so hashtags are only recorded when actually present in returned title/caption text, and quoted queries in `app/engine/query_generator.py` (`site:instagram.com/reel/ "{title}" scenepack`, `site:instagram.com "{hashtag_main}"`).
2. **Instagram Pack Posts Without Word "scenepack" (`app/engine/relevance.py`):**
   - *Issue:* Genuine Instagram packs formatted as `"The Narrator All Scenes | Fight Club (1999) | Native 4K 23.976fps Mega link"` were dropped.
   - *Fix:* Added pack-distribution indicators (`all scenes`, `my scenes`, `for intros`, `mega nz`, `terabox`, `drive link`, `24fps`, `30fps`, `23 976`, `remux`, `please credit`, `no need to credit`) so 3+ supporting pack signals pass while ordinary 2-signal `4K 2160p` movie clips stay rejected.
3. **Concatenated Quality Claims (`app/providers/youtube.py`):**
   - *Issue:* Titles like `4K60FPS` did not extract `60fps (creator-claimed)` due to `\b` word-boundary before `60fps`.
   - *Fix:* Updated regex to handle `4k60fps` / `1080p60fps`.

---

## 4. Live Local Browser Verification

Server running at `http://127.0.0.1:8000` verified in a live browser session:
- **Initial Load (`1280x800`):** HTTP 200, `SceneFinder`, `Less searching. More editing.`, `0` console errors.
- **Live Search #1 (`"Interstellar"`, Enter key):** `Query: "Interstellar" • 4262 ms`, `7 results` on YouTube (`watch?v=...` links + thumbnails), `10 results` on Instagram (`8` `/p/`, `2` `/reel/`).
- **Live Search #2 (`"Breaking Bad"`, Search button):** `Query: "Breaking Bad" • 1941 ms`, `8 results` on YouTube, `15 results` on Instagram, clean replacement of prior results.
- **Mobile (`375x812`):** Responsive vertical stacking, `0` horizontal overflow, `0` console errors across all steps.
