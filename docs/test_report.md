# SceneFinder V2 Test & Verification Report

**Report Date:** December 14–15, 2026  
**Environment:** Windows, Python 3.13.13 (`.venv`), FastAPI 0.168.0, HTTPX 0.29.0, `google-genai` 1.75.0, Pytest 8.4.2  
**Configured Providers:** `youtube_data_api_v3` (`YOUTUBE_API_KEY`), `serper` (`SERPER_API_KEY`), TMDB (`TMDB_API_KEY` via `https://api.tmdb.org/3`), Google Gemini (`GEMINI_API_KEY`, primary `gemini-3.5-flash-lite`, single fallback `gemini-3.1-flash-lite`)

---

## 1. Automated Test Suite Results

### Offline Unit & Mocked Integration Suite (`38/38 PASSED`)
Executed cleanly in sandboxed mode (`--ignore=tests/test_live_integration.py --ignore=tests/test_live_v2.py`):
- **V1 Unit Tests (`tests/test_engine.py`, `tests/test_cache.py`):** **17/17 PASSED**
  - Whitespace/Unicode normalization, punctuation/season/year preservation, empty/oversized rejection.
  - YouTube & Instagram URL validation, canonicalization, case-sensitive Instagram shortcode preservation, rejection of `/popular/`, `/explore/tags/`, and profile pages.
  - Relevance filtering, concatenated `4k60fps` quality badge extraction, anti-snippet-pollution guards, deduplication, and SQLite TTL expiration.
- **V1 Mocked Integration (`tests/test_integration_mocked.py`):** **5/5 PASSED**
  - Concurrent YouTube/Instagram execution, SQLite caching, error isolation, FastAPI `/api/search` & `/api/health`.
- **V2 TMDB & Gemini Unit/Mocked Tests (`tests/test_v2_tmdb_and_gemini.py`):** **10/10 PASSED**
  - Query hint parsing (year/season) and TMDB role/generic credit cleanup.
  - TMDB TV `aggregate_credits` + duplicate role merging across seasons.
  - Title ambiguity vs clear resolution vs unknown/character-only inputs (`not_found`), plus `missing_credentials`.
  - Strict Gemini validation rejecting unknown TMDB IDs, duplicates, self-pairings, and unsafe/title-colliding aliases.
  - Graceful `tmdb_fallback` (with `pairs=[]`, never invented pairs) when Gemini fails.
  - 7-day SQLite analysis cache reuse across identical requests.
  - HTTP 503 single-switch to alternative model (`gemini-3.1-flash-lite`), verification that `google-genai` SDK `retry_options.attempts == 1` (disabling hidden 5x SDK retries), and bounded termination (max 2 attempts total) when both models return 503.
  - Multi-event-loop `SearchServiceV2` lifecycle reuse and cleanup without `RuntimeError: Event loop is closed`.
- **V2 Relevance, Budget & API Route Tests (`tests/test_v2_relevance_and_budget.py`):** **6/6 PASSED**
  - Ambiguous character rejection (`Tokyo Japan Travel Vlog`, actor-only movies, fan tributes, description-only character tag spam, polluted Instagram snippets).
  - Duo evidence requirement rejecting single-character packs or comments mentioning the second character.
  - Intitle-safe query planning for ambiguous names, SQLite daily quota tracking, per-request budget caps, request coalescing, and secret-free `/api/health` + `/api/v2/*` routes.

### Full Live + Offline Pytest Suite (`42/42 PASSED` pre-UI badge patch)
Executed outside sandbox (`BypassSandbox: true`, `pytest -v d:\SCENEFINDER\tests`):
- **All 38 offline tests + 4 live integration tests PASSED (`32.39s`):**
  - `tests/test_live_integration.py::test_live_youtube_discovery` (`Interstellar`) -> PASSED
  - `tests/test_live_integration.py::test_live_instagram_discovery` (`Breaking Bad`) -> PASSED
  - `tests/test_live_v2.py::test_live_v2_money_heist_three_section_discovery` (TMDB `71446`, 3-section discovery, budget compliance, pending deferred groups) -> PASSED
  - `tests/test_live_v2.py::test_live_v2_general_and_character_independent_of_gemini` (`Breaking Bad`, TMDB `1396`, Gemini mocked `503 PROVIDER_ERROR`, live TMDB + YouTube + Instagram General & Character groups succeeded independently) -> PASSED

---

## 2. Gemini Model Availability & Fallback Behavior Verification

Executed direct one-shot check (`http_options.retry_options.attempts=1`, 10s HTTP timeout):
- **Configured Model (`gemini-3.5-flash-lite`):** Listed in `client.models.list()`, supports structured JSON output (`ThinkingConfig(thinking_level=MINIMAL)`), returned **HTTP 200** in `3375.8 ms` on minimal verification.
- **Earlier Baseline Models Tested:** `gemini-2.5-flash` and `gemini-2.5-flash-lite` previously returned **HTTP 404** (`NOT_FOUND` on this API key project).
- **Configured Single Fallback Model (`gemini-3.1-flash-lite`):** Verified present in `client.models.list()`.
- **Observed Live 503 Handling (`Breaking Bad` Run):** During one live benchmark run, `gemini-3.5-flash-lite` returned **HTTP 503**, `GeminiProvider` attempted **only** `gemini-3.1-flash-lite` once (returned **HTTP 504**), stopped at `gemini_requests=2`, and degraded cleanly to `tmdb_fallback` while General (`11 YT, 11 IG`) and Character (`Walter White`, `Jesse Pinkman`, `Skyler White`, `Walter White Jr.`) discovery completed normally.

---

## 3. Live Five-Title V2 Benchmark (`use_cache=False`, Budgeted: `YT<=8`, `Serper<=10`)

| Query | TMDB ID / Type | Intel Source & Model | Total Time (ms) | Budget Used (YT / Serper) | General (YT / IG) | Searched Character Hits | Searched Duo Hits |
| :--- | :--- | :--- | ---: | ---: | :--- | :--- | :--- |
| **Money Heist** | `71446` (TV) | `tmdb_gemini` (`gemini-3.5-flash-lite`) | 13,972.7 | 8 / 9 | 10 YT / 6 IG | `Tokyo` (5 YT, 2 IG), `The Professor` (2 IG), `Berlin` (2 YT) + reuse (`Rio`, `Nairobi` 1 YT each) | `Tokyo & Rio` (2 YT), `Professor & Raquel` (0 — false solo match eliminated) |
| **Breaking Bad** | `1396` (TV) | `tmdb_gemini` (`gemini-3.5-flash-lite`) | 11,635.1 | 7 / 9 | 10 YT / 12 IG | `Walter White` (7 YT, 1 IG), `Jesse Pinkman` (5 YT, 7 IG), `Saul Goodman` (2 IG), `Gustavo Fring` (6 YT, 1 IG) | 0 (both searched cleanly) |
| **Peaky Blinders** | `60574` (TV) | `tmdb_gemini` (`gemini-3.5-flash-lite`) | 16,036.6 | 7 / 9 | 9 YT / 1 IG | `Thomas Shelby` (7 YT), `Arthur Shelby` (1 IG), `John Shelby` (1 YT, 2 IG) | `Thomas Shelby & Grace Burgess` (1 IG) |
| **Interstellar** | `157336` (Movie) | `tmdb_gemini` (`gemini-3.5-flash-lite`) | 11,827.0 | 8 / 9 | 7 YT / 5 IG | `Cooper` (1 IG), `Brand` (1 IG), `Murph` (1 IG) | `Cooper & Murph` (1 IG) |
| **Yeh Jawaani Hai Deewani** | `185008` (Movie) | `tmdb_gemini` (`gemini-3.5-flash-lite`) | 11,658.1 | 8 / 9 | 2 YT / 0 IG | 0 matched (niche title nicknames/title formatting) | 0 matched |

- **Warm Cache Check (`Money Heist`, second `use_cache=True` run):** `770.07 ms`, `general_cached=True`, `analysis_cached=True`, `tmdb_requests=0`, `gemini_requests=0`, `serper_requests=0`.

---

## 4. Browser Verification & Destination Link Verification

### Web UI (`http://127.0.0.1:8000`)
- **Desktop (`1280x800`) & Mobile (`375x812`):** Rendered cleanly in dark mode with TMDB attribution, copyright notice, and **0 console errors / 0 uncaught page errors**.
- **Progressive 3-Section Loading (`Money Heist`, Enter key):** Showed loading states immediately (`Querying YouTube...`, `Analyzing TMDB/Gemini...`), then populated General, Character (`4/10 searched`, 6 pending), and Character Duo (`2/5 searched`, 3 pending) groups with Instagram cards labeled `Index caption (unverified)`.
- **On-Demand Pending Expansion:** Expanding `Stockholm` sent `POST /api/v2/expand` (`HTTP 200`) and incremented the Character Scenepacks header badge cleanly from `7/10 searched` to `8/10 searched`.
- **Rapid Search Switching (`Breaking Bad` -> `Interstellar`):** `AbortController` canceled the superseded in-flight request (`net::ERR_ABORTED`), leaving **0** stale results on screen.
- **Note on YouTube Quota During Extensive Manual/Browser Runs:** After repeated live test runs against Google Cloud's daily YouTube quota, YouTube returned `Quota exhausted` / `Provider rate limit exceeded.` on uncached YouTube queries while cached results, TMDB resolution, and Instagram/Serper discovery continued functioning normally.

### Read-Only Instagram Destination Verification (3/3 Confirmed)
1. `https://www.instagram.com/p/DOk0dHoCKxB/` -> Publicly rendered Tokyo Money Heist scenepack post (`ginger_bricks2`, Mega.nz link, `#moneyhiest #tokyo`).
2. `https://www.instagram.com/p/CmELavyIWGd/` -> Publicly rendered The Professor Money Heist scenepack post (`xolosceness`, `"The Professor Scenepack"`, 1080p S5 V1+2).
3. `https://www.instagram.com/p/Cn3RQB1riE1/` -> Publicly rendered Cooper & Murph Interstellar scenepack post (`eulmerzscenes`, `"• murph & cooper scenepack"`, 1080p).

---

## 5. V2 Quota & Duo Coverage Optimization (*The Vampire Diaries* Diagnosis)

### Root Cause Diagnosed
1. **Quota Exhaustion Source:** Inspection of `data/scenefinder_cache.db` (`daily_quota_usage`) showed `('2026-12-15', 'youtube_search', 90)` against `v2_daily_youtube_limit=90`, while isolated live testing confirmed the actual Google Cloud YouTube API key still returned HTTP 200. Before optimization, uncached searches also spent up to `2` General + `4` Character YT calls unconditionally, leaving insufficient margin for Duos, and `reserve_youtube` charged `DailyQuotaTracker` even on upstream 403/429 rejections while reporting both internal limits and upstream 403/429 identically as `rate_limited` ("Quota exhausted").
2. **Low Duo Yield:** `GeminiProvider` did not request series abbreviations (e.g. `TVD`), short editor character nicknames, or fandom ship/pairing portmanteaus (`pair_aliases`, e.g. `Delena`), `build_duo_queries` ignored `pair_aliases` with `youtube_limit=1`, and `assess_duo_candidate` rejected distinctive single-word pairing aliases if ambiguous first names lacked the full series title.

### Implemented Improvements & Post-Optimization Verification
- **Offline Regression Suite (`41/41 PASSED`):** Added `TestAdaptivePlanningDuoReservationAndQuotaDistinction` verifying ship-alias/abbreviation query planning (`Delena scenepack`, `TVD`), preserved Instagram `source_title` anti-pollution filtering, adaptive General early-stop (`5+` hits -> 1 call), guaranteed Duo budget holdback + surplus redistribution, separate `2`-call `expand_group` budget, 403 quota refund + early-stop, and distinct `partial_results`, `budget_exhausted` (`search_budget` vs `daily_limit`), `rate_limited` (`upstream_provider`), and `no_results` states.
- **Economical Live Test (`The Vampire Diaries`, isolated fresh DB):** General (`10 YT, 9 IG`) stopped adaptively after `1` YT + `1` Serper call; top 4 characters (`Stefan`: `7 YT / 3 IG`, `Damon`: `8 YT / 3 IG`, `Bonnie`: `6 YT / 4 IG`, `Elena`: `4 YT [reused, 0 YT calls!] / 4 IG`) used only `4` YT search calls total (`4/8`, saving 50%) and `5` Serper calls (`5/10`), leaving `4 YT` + `5 Serper` headroom for Duos. Live Gemini returned transient `HTTP 503` (`gemini-3.5-flash-lite`) / `HTTP 504` (`gemini-3.1-flash-lite`), so live AI duo generation for TVD remained temporarily blocked upstream while General + Character retrieval completed normally via `tmdb_fallback`.
