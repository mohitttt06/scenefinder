# SceneFinder

**Less searching. More editing.**

SceneFinder is an automated scenepack discovery engine for video editors. Enter a movie, web series, or character name once, and SceneFinder concurrently searches **YouTube** and **Instagram** (via permitted APIs), filters out reviews/trailers/tutorials/fan-edits, removes duplicates, and returns direct links to the original videos, posts, and reels.

> **Responsible Usage Notice:** SceneFinder is a discovery and linking tool only. It does not download, host, or distribute copyrighted footage. Users are responsible for verifying copyright and obtaining appropriate permissions before reusing any footage.

---

## Technology Stack

- **Backend:** Python 3.11+ (tested on Python 3.13.13), FastAPI, Uvicorn
- **HTTP & Concurrency:** HTTPX (`AsyncClient` with connection pooling), `asyncio`
- **Validation & Config:** Pydantic v2, `pydantic-settings`, `python-dotenv`
- **Cache:** SQLite (TTL-based per-platform cache, parameterized queries)
- **Frontend:** HTML5, CSS3, Vanilla JavaScript (served by FastAPI, XSS-safe DOM rendering)
- **Testing:** Pytest, `pytest-asyncio`

---

## Folder Structure

```text
SceneFinder/
├── app/
│   ├── main.py                 # FastAPI app + static frontend serving
│   ├── config.py               # Environment & settings loader
│   ├── models.py               # Pydantic response & status schemas
│   ├── api/
│   │   └── search.py           # GET /api/search and GET /api/health
│   ├── providers/
│   │   ├── base.py             # Shared HTTP retry, timeout, and error mapping
│   │   ├── youtube.py          # YouTube Data API v3 provider (search.list + videos.list)
│   │   ├── instagram.py        # Instagram router + Meta Graph Hashtag adapter
│   │   └── web_search.py       # Serper, Tavily, and Brave web-search adapters for IG
│   ├── engine/
│   │   ├── query_generator.py  # Dynamic template-based query & hashtag generator
│   │   ├── normalizer.py       # Input normalization, URL validation, duration parser
│   │   ├── relevance.py        # Context-aware rule-based scenepack filter
│   │   ├── ranking.py          # Relevance & quality-aware ranking
│   │   ├── deduplication.py    # Canonical ID deduplication
│   │   └── search_service.py   # Concurrent orchestration + SQLite TTL caching
│   └── storage/
│       └── cache.py            # SQLite TTL cache (never caches transient errors)
├── frontend/
│   ├── index.html
│   ├── style.css
│   └── script.js
├── scripts/
│   ├── test_instagram.py       # Standalone Phase 1 Instagram PoC CLI
│   ├── test_youtube.py         # Standalone YouTube retrieval CLI
│   └── benchmark.py            # Multi-query search benchmark CLI
├── tests/
│   ├── test_engine.py          # Unit tests (queries, URLs, relevance, dedup, ranking)
│   ├── test_cache.py           # Unit tests (SQLite TTL & error non-caching)
│   ├── test_integration_mocked.py  # Mocked integration & API tests
│   └── test_live_integration.py    # Live API tests (run when keys are present)
├── docs/
│   ├── retrieval_research.md   # Instagram & YouTube API/quota research
│   └── test_report.md          # Verification & test execution summary
├── .env.example
├── .gitignore
├── requirements.txt
├── start.bat                   # Optional Windows quick-start script
└── README.md
```

---

## Windows Setup Instructions

### 1. Prerequisites
- **Python 3.11 or later** (verify with `python --version`)
- **YouTube Data API v3 key** (for YouTube discovery)
- **Instagram discovery key** (`SERPER_API_KEY` recommended, or `TAVILY_API_KEY`, `BRAVE_API_KEY`, or Meta Graph credentials)

### 2. Create a Virtual Environment & Install Dependencies
Open PowerShell or Command Prompt inside the `SceneFinder` folder:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

*(If `python` opens the Microsoft Store alias on your PC, run `C:\Users\<YourUser>\AppData\Local\Programs\Python\Python313\python.exe -m venv .venv`.)*

### 3. Configure `.env`
Copy `.env.example` to `.env`:

```powershell
copy .env.example .env
```

Edit `.env` and add your keys (never commit `.env` to Git).

#### Obtaining a YouTube Data API v3 Key
1. Go to [Google Cloud Console](https://console.cloud.google.com/).
2. Create or select a project.
3. Navigate to **APIs & Services -> Library**, search for **YouTube Data API v3**, and click **Enable**.
4. Go to **APIs & Services -> Credentials -> Create Credentials -> API key**.
5. Set `YOUTUBE_API_KEY=your_key_here` in `.env`.

#### Configuring Instagram Discovery
Instagram blocks unauthenticated automated scraping on `/popular/` and `/explore/tags/` pages (returning login-gated HTML). SceneFinder uses interchangeable, permitted API adapters:

- **Option A — Serper API (Recommended free start):**
  1. Sign up at [serper.dev](https://serper.dev/) (**2,500 free queries**, no credit card required).
  2. Set `SERPER_API_KEY=your_key_here` in `.env` (keep `INSTAGRAM_PROVIDER=auto` or `serper`).
- **Option B — Tavily Search API:**
  1. Sign up at [tavily.com](https://tavily.com/) (**1,000 free credits/month**, no credit card required).
  2. Set `TAVILY_API_KEY=your_key_here` in `.env`.
- **Option C — Brave Search API:**
  1. Sign up at [brave.com/search/api](https://brave.com/search/api/) (**$5/month free credits**, ~1,000 queries/month; credit card required).
  2. Set `BRAVE_API_KEY=your_key_here` in `.env`.
- **Option D — Official Meta Instagram Hashtag Search API:**
  1. Requires an Instagram Business/Creator account linked to a Meta App approved for `Instagram Public Content Access` and `instagram_basic`.
  2. Set `INSTAGRAM_ACCESS_TOKEN` and `INSTAGRAM_BUSINESS_ACCOUNT_ID` in `.env`.

---

## Environment Variables Reference

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `YOUTUBE_API_KEY` | For YouTube | `""` | Google Cloud YouTube Data API v3 key |
| `YOUTUBE_MAX_QUERIES_PER_SEARCH` | No | `2` | Max `search.list` calls per user search (1-5) |
| `YOUTUBE_RESULTS_PER_QUERY` | No | `15` | Results requested per `search.list` call (1-50) |
| `INSTAGRAM_PROVIDER` | No | `auto` | `auto`, `serper`, `tavily`, `brave`, or `meta_graph` |
| `INSTAGRAM_MAX_QUERIES_PER_SEARCH` | No | `3` | Max upstream IG/web queries per user search (1-6) |
| `INSTAGRAM_RESULTS_PER_QUERY` | No | `10` | Hits requested per query (1-20) |
| `SERPER_API_KEY` | Optional IG | `""` | Serper Google Search JSON API key |
| `TAVILY_API_KEY` | Optional IG | `""` | Tavily Search API key |
| `BRAVE_API_KEY` | Optional IG | `""` | Brave Search API key |
| `INSTAGRAM_ACCESS_TOKEN` | Optional IG | `""` | Meta Graph API token |
| `INSTAGRAM_BUSINESS_ACCOUNT_ID` | Optional IG | `""` | Meta IG Business/Creator User ID |
| `META_GRAPH_API_VERSION` | No | `v22.0` | Meta Graph API version |
| `DEFAULT_MAX_RESULTS_PER_PLATFORM` | No | `15` | Default result cap per platform |
| `HTTP_TIMEOUT_SECONDS` | No | `10.0` | Upstream HTTP timeout |
| `HTTP_MAX_RETRIES` | No | `2` | Bounded retries on 5xx / timeout / short 429 |
| `MAX_CONCURRENT_REQUESTS` | No | `6` | Bounded upstream concurrency |
| `CACHE_ENABLED` | No | `true` | Enable SQLite TTL cache |
| `CACHE_DB_PATH` | No | `data/scenefinder_cache.db` | SQLite cache file path |
| `CACHE_TTL_SECONDS` | No | `1800` | Cache TTL in seconds (30 minutes) |

---

## Running the Website

Activate `.venv` and start Uvicorn:

```powershell
.venv\Scripts\activate
uvicorn app.main:app --reload
```

Or double-click / run `start.bat` on Windows.

Then open your browser to:
- **Web UI:** [http://127.0.0.1:8000](http://127.0.0.1:8000)
- **Health Check:** [http://127.0.0.1:8000/api/health](http://127.0.0.1:8000/api/health)
- **API Docs (Swagger):** [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)

---

## Running Tests & Standalone Scripts

### Automated Test Suite
```powershell
.venv\Scripts\activate
pytest -v
```
- Unit and mocked integration tests always run offline.
- Live integration tests (`tests/test_live_integration.py`) automatically run when `YOUTUBE_API_KEY` and/or an Instagram provider key are configured in `.env`.

### Standalone CLI Verification Scripts
```powershell
python scripts/test_instagram.py "Breaking Bad"
python scripts/test_instagram.py --all-titles
python scripts/test_youtube.py "Breaking Bad"
python scripts/benchmark.py --no-cache
```

---

## Provider Limits & Potential Costs

1. **YouTube Data API v3:** Free within quota. As of June 2026, `search.list` uses a dedicated bucket of **100 calls/day** per Google Cloud project (`1 unit/call`), while `videos.list` uses `1 unit/call` from the general 10,000-unit pool. Keep `YOUTUBE_MAX_QUERIES_PER_SEARCH=2` and `CACHE_ENABLED=true` to conserve quota (~50 uncached searches/day, unlimited cached searches).
2. **Serper API:** 2,500 free queries one-time on signup; paid prepaid tiers start around \$50 / 50,000 queries.
3. **Tavily API:** 1,000 free credits/month; PAYGO beyond free tier (\$0.008/credit).
4. **Brave Search API:** \$5/month free credits (~1,000 queries/month); \$5 per 1,000 requests thereafter.
5. **Meta Instagram Hashtag Search API:** Free API access, but limited to **30 unique hashtags per rolling 7-day window** per Business/Creator account and requires Meta App Review.

---

## Known Limitations

- **Instagram Coverage:** Web search adapters (`serper`, `tavily`, `brave`) only discover publicly indexed `/p/` and `/reel/` URLs; private, unindexed, or newly posted Instagram reels may not appear. When no Instagram provider key is configured, SceneFinder displays a clear configuration message and separate manual hashtag lookup links.
- **Creator Quality Claims:** Phrases like `4K`, `1080p`, `60fps`, `No Watermark`, and `No Subtitles` are parsed from creator titles/descriptions and explicitly labeled `(creator-claimed)`. YouTube's `definition="hd"` flag does not verify exact resolution.
- **Rule-Based Filtering:** Deterministic rules filter out reviews, trailers, tutorials, and fan edits without paid AI calls, though ambiguous character-only searches or unconventional video titles may require user judgment.

---

## Troubleshooting

- **`python` is not recognized or opens Microsoft Store:** Check your Python path (`where.exe py` or `C:\Users\<User>\AppData\Local\Programs\Python\Python313\python.exe`) and recreate `.venv` using that executable.
- **YouTube shows `missing_credentials` or `access_restricted`:** Verify `YOUTUBE_API_KEY` in `.env`, confirm **YouTube Data API v3** is enabled in Google Cloud Console, and restart the Uvicorn server.
- **YouTube shows `rate_limited`:** You hit the 100-call/day `search.list` default quota. Enable caching (`CACHE_ENABLED=true`) or request a quota extension in Google Cloud Console.
- **Instagram shows `missing_credentials`:** Add `SERPER_API_KEY` or `TAVILY_API_KEY` to `.env` and restart the server.
