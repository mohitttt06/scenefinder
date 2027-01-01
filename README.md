# SceneFinder

**Less searching. More editing.**

SceneFinder is an intelligent, movie-aware and series-aware scenepack discovery engine for video editors. Enter a movie or web series name once, and SceneFinder automatically resolves the title via **TMDB**, discovers key characters and meaningful character pairs via **Google Gemini** (with deterministic TMDB cast fallback if AI is unavailable), and concurrently searches **YouTube** and **Instagram** into three organized sections:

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

