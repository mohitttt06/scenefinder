# SceneFinder V2

**Less searching. More editing.**

SceneFinder V2 is an intelligent, movie-aware and series-aware scenepack discovery engine for video editors. Enter a movie or web series name once, and SceneFinder automatically resolves the title via **TMDB**, discovers key characters and meaningful character pairs via **Google Gemini** (with deterministic TMDB cast fallback if AI is unavailable), and concurrently searches **YouTube** and **Instagram** into three organized sections:

1. **General Scenepacks** — full movie/series scenepacks (enriched with TMDB original/alternative titles).
2. **Character Scenepacks** — character-specific scenepacks grouped by important cast members.
3. **Character Duo Scenepacks** — curated relationship/rivalry/partner duo scenepacks requiring evidence for both characters.

> **Responsible Usage Notice:** SceneFinder is a discovery and linking tool only. It does not download, host, or distribute copyrighted footage. Users are responsible for verifying copyright and obtaining appropriate permissions before reusing any footage.
>
> **TMDB Attribution:** This product uses the TMDB API but is not endorsed or certified by TMDB.

---

## Technology Stack

- **Backend:** Python 3.11+ (tested on Python 3.13.13), FastAPI, Uvicorn
- **HTTP & Concurrency:** HTTPX (`AsyncClient` with connection pooling), `asyncio`
- **Metadata & AI Intelligence:** TMDB API v3 (`api.tmdb.org/3`), official `google-genai` SDK (`gemini-3.5-flash-lite` primary + single `gemini-3.1-flash-lite` fallback)
- **Validation & Config:** Pydantic v2, `pydantic-settings`, `python-dotenv`
- **Cache & Budgeting:** SQLite (TTL cache for search results, 7-day cache for TMDB/Gemini analyses, daily API quota tracker)
- **Frontend:** HTML5, CSS3, Vanilla JavaScript (served by FastAPI, XSS-safe DOM rendering, progressive 3-section loading, `AbortController` race-condition protection)
- **Testing:** Pytest, `pytest-asyncio`

---

## Folder Structure

```text
SceneFinder/
├── app/
│   ├── main.py                      # FastAPI app, static frontend & lifecycle cleanup
│   ├── config.py                    # V1 & V2 environment configuration & budgets
│   ├── models.py                    # V1 response & /api/health schemas
│   ├── models_v2.py                 # V2 TMDB, Gemini, group & budget Pydantic schemas
│   ├── api/
│   │   └── search.py                # /api/search, /api/v2/plan, /api/v2/search, /api/v2/expand, /api/health
│   ├── providers/
│   │   ├── base.py                  # Shared HTTP retry, timeout, and error mapping
│   │   ├── youtube.py               # YouTube Data API v3 provider (search.list + videos.list)
│   │   ├── instagram.py             # Instagram router + Meta Graph Hashtag adapter
│   │   ├── web_search.py            # Serper, Tavily, Brave adapters (source_title anti-pollution fixes)
│   │   ├── tmdb.py                  # TMDB movie/TV search, details, credits, aggregate_credits
│   │   └── gemini.py                # Official google-genai structured output provider
│   ├── engine/
│   │   ├── query_generator.py       # Dynamic general query & hashtag generator
│   │   ├── normalizer.py            # Input normalization, URL validation, duration parser
│   │   ├── relevance.py             # General rule-based scenepack filter
│   │   ├── ranking.py               # Relevance & quality-aware ranking
│   │   ├── deduplication.py         # Canonical ID deduplication
│   │   ├── search_service.py        # V1 general search orchestration
│   │   ├── title_resolver.py        # TMDB disambiguation, year/season hints & candidate scoring
│   │   ├── character_discovery.py   # Strict Gemini validation & TMDB cast fallback
│   │   ├── search_planner.py        # Context-aware General/Character/Duo query builder
│   │   ├── character_relevance.py   # Primary-title character & duo filtering (prevents tag spam/pollution)
│   │   ├── request_budget.py        # Per-search budgets, SQLite daily quota tracker, IP rate limiter
│   │   └── search_service_v2.py     # Progressive V2 orchestrator, coalescing, reuse & caching
│   └── storage/
│       └── cache.py                 # SQLite TTL cache (versioned IG keys, never caches errors)
├── frontend/
│   ├── index.html
│   ├── style.css
│   └── script.js
├── scripts/
│   ├── test_instagram.py            # Standalone Phase 1 Instagram PoC CLI
│   ├── test_youtube.py              # Standalone YouTube retrieval CLI
│   └── benchmark.py                 # Multi-query search benchmark CLI
├── tests/
│   ├── test_engine.py               # V1 query, URL, relevance, IG anti-pollution & ranking tests
│   ├── test_cache.py                # SQLite TTL & error non-caching tests
│   ├── test_integration_mocked.py   # V1 mocked concurrent & FastAPI route tests
│   ├── test_live_integration.py     # Live V1 YouTube & Instagram tests
│   ├── test_v2_tmdb_and_gemini.py   # TMDB parsing, Gemini validation, 503 fallback & loop lifecycle tests
│   ├── test_v2_relevance_and_budget.py  # Character/duo filtering, budgets, coalescing & V2 API tests
│   └── test_live_v2.py              # Live 3-section V2 & Gemini-independent fallback tests
├── docs/
│   ├── retrieval_research.md        # Instagram & YouTube API/quota research
│   └── test_report.md               # V1 & V2 verification & benchmark summary
├── .env.example
├── .gitignore
├── requirements.txt
├── start.bat
└── README.md
```

---

## Windows Setup Instructions

### 1. Prerequisites
- **Python 3.11 or later** (verify with `python --version`)
- **YouTube Data API v3 key** (`YOUTUBE_API_KEY`)
- **Instagram discovery key** (`SERPER_API_KEY` recommended, or `TAVILY_API_KEY`, `BRAVE_API_KEY`, or Meta Graph credentials)
- **TMDB API key** (`TMDB_API_KEY` — v3 API key or v4 Read Access Token for character discovery)
- **Google Gemini API key** (`GEMINI_API_KEY` — optional for duo & alias intelligence; falls back to TMDB cast automatically if unavailable)

### 2. Create a Virtual Environment & Install Dependencies
Open PowerShell or Command Prompt inside `d:\SCENEFINDER`:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure `.env`
Copy `.env.example` to `.env`:

```powershell
copy .env.example .env
```

Edit `.env` and fill in your credentials (never commit `.env` to Git):

- **YouTube Data API v3:** Google Cloud Console -> Enable **YouTube Data API v3** -> Create API Key -> set `YOUTUBE_API_KEY`.
- **Instagram Discovery (Serper recommended free tier):** Sign up at [serper.dev](https://serper.dev/) (2,500 free queries, no card required) -> set `SERPER_API_KEY`.
- **TMDB API Key:** Register for a non-commercial developer key at [developer.themoviedb.org](https://developer.themoviedb.org/) -> set `TMDB_API_KEY`.
  - *Connectivity Note:* Some regional ISPs interfere with `api.themoviedb.org` DNS resolution. SceneFinder defaults `TMDB_BASE_URL=https://api.tmdb.org/3` (TMDB's official alternate endpoint), which works directly without proxy hacks.
- **Google Gemini API Key:** Create a free-tier key in Google AI Studio -> set `GEMINI_API_KEY`. Defaults to `GEMINI_MODEL=gemini-3.5-flash-lite` (using minimal thinking level for speed) with a single fallback attempt to `GEMINI_FALLBACK_MODEL=gemini-3.1-flash-lite` only on HTTP `503`/`404` (`HttpRetryOptions(attempts=1)` disables hidden SDK multi-retry loops).

---

## Environment Variables Reference

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `YOUTUBE_API_KEY` | For YouTube | `""` | Google Cloud YouTube Data API v3 key |
| `SERPER_API_KEY` | Recommended IG | `""` | Serper Google Search JSON API key |
| `TAVILY_API_KEY` | Optional IG | `""` | Tavily Search API key |
| `BRAVE_API_KEY` | Optional IG | `""` | Brave Search API key |
| `INSTAGRAM_ACCESS_TOKEN` | Optional IG | `""` | Official Meta Graph API token |
| `INSTAGRAM_BUSINESS_ACCOUNT_ID` | Optional IG | `""` | Meta IG Business/Creator User ID |
| `TMDB_API_KEY` | For V2 Characters | `""` | TMDB v3 API key or v4 Bearer token |
| `TMDB_BASE_URL` | No | `https://api.tmdb.org/3` | TMDB API base URL |
| `TMDB_LANGUAGE` | No | `en-US` | Metadata language |
| `TMDB_MAX_CAST_CANDIDATES` | No | `30` | Cast entries supplied for character selection (5-60) |
| `GEMINI_API_KEY` | Optional V2 Duos | `""` | Google Gemini API key |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Primary lightweight Gemini model |
| `GEMINI_FALLBACK_MODEL` | No | `gemini-3.1-flash-lite` | Single fallback model tried only on 503/404 |
| `GEMINI_MAX_CHARACTERS` | No | `10` | Max discovered character groups (3-15) |
| `GEMINI_MAX_PAIRS` | No | `5` | Max discovered duo groups (1-8) |
| `V2_INITIAL_YOUTUBE_BUDGET` | No | `8` | Max YouTube search calls per uncached V2 search |
| `V2_INITIAL_SERPER_BUDGET` | No | `10` | Max Serper requests per uncached V2 search |
| `V2_AUTO_SEARCH_CHARACTERS` | No | `4` | Character groups auto-searched initially |
| `V2_AUTO_SEARCH_PAIRS` | No | `2` | Duo groups auto-searched initially |
| `V2_DAILY_YOUTUBE_LIMIT` | No | `90` | App-level daily YouTube search safety cap |
| `V2_DAILY_SERPER_LIMIT` | No | `200` | App-level daily Serper safety cap |
| `CACHE_ENABLED` | No | `true` | Enable SQLite TTL cache |
| `CACHE_TTL_SECONDS` | No | `1800` | Search result cache TTL (30 minutes) |
| `ANALYSIS_CACHE_TTL_SECONDS` | No | `604800` | TMDB & Gemini analysis cache TTL (7 days) |

---

## Running the Website

```powershell
.venv\Scripts\activate
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open:
- **Web UI:** [http://127.0.0.1:8000](http://127.0.0.1:8000)
- **Health Check:** [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)
- **API Docs (Swagger):** [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)

---

## Running Tests

```powershell
.venv\Scripts\activate
# Offline unit & mocked integration tests (38 tests):
pytest -v tests --ignore=tests/test_live_integration.py --ignore=tests/test_live_v2.py

# Complete suite including live API tests (requires .env keys & network):
pytest -v tests
```

---

## Provider Limits & Known Limitations

1. **YouTube Data API v3 Quota:** `search.list` consumes `100` units per call out of Google Cloud's default `10,000` units/day project quota (or the dedicated daily `search.list` quota bucket), so uncached V2 searches are conservatively budgeted (`8` YT search calls per cold search -> ~12 uncached searches/day without exceeding free quota; warm cached searches use `0`). If the Google Cloud project hits YouTube's daily limit, SceneFinder displays `Quota exhausted` on YouTube while keeping cached results and Instagram discovery working.
2. **Instagram Discovery via Web Search (`serper`):** Discovers only publicly indexed `/p/` and `/reel/` URLs. To prevent Google comment/recommended-grid snippet pollution, Character & Duo filtering evaluates only the indexed `source_title` and `matched_hashtag` (never unverified snippet continuations) and displays `Index caption (unverified)` on every card.
3. **Character/Duo Attribution Rule:** To prevent general compilation packs (`"Interstellar Scene Pack"`) or hashtag-stuffed descriptions from polluting character or duo sections, character/duo matching requires title-level evidence (`source_title` / YouTube `title` / hashtag) for the target character (or both characters in a duo).
4. **Gemini Availability & Fallback:** Free-tier Gemini models (`gemini-3.5-flash-lite` / `gemini-3.1-flash-lite`) can experience transient HTTP `503`/`504` spikes under load. SceneFinder attempts at most 1 primary + 1 alternative request with zero SDK hidden retries, then falls back seamlessly to TMDB cast discovery (`tmdb_fallback`) so General and Character sections continue working without duos.
5. **Regional Indie / Niche Coverage:** For niche or older regional titles (e.g. *Yeh Jawaani Hai Deewani*), creators often use informal nicknames/abbreviations (`"YJHD"`, `"Bunny"`, `"Naina"`), so some character/duo slots may legitimately return `No relevant results`.
