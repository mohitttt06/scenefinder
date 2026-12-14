# SceneFinder Retrieval Research & Architecture Decisions

**Date:** December 2026  
**Scope:** Phase 1 & Phase 2 investigation of permitted, reliable retrieval mechanisms for Instagram and YouTube scenepack discovery.

---

## 1. Architectural Inspiration from Reference Repository

We inspected `mohitttt06/imaginecup-traceit-backend` (`reddit_scanner.py`, `app.py`, `requirements.txt`). Key patterns adopted:
- Clean separation between platform scanner/provider logic and backend orchestration.
- Explicit HTTP status code checking (`429` rate-limit detection, non-`200` error handling) rather than assuming success.
- Concurrent execution across multiple query targets (upgraded from `ThreadPoolExecutor` + `requests` to `asyncio` + `httpx.AsyncClient` connection pooling).
- Deduplication by canonical platform identifier prior to persistence/output.
- Graceful per-source failure handling so one failed upstream source does not crash the entire pipeline.

---

## 2. Instagram Retrieval Investigation (Highest-Risk Integration)

Unlike Reddit's public JSON feeds, Instagram does **not** expose an unauthenticated public JSON search API.

### 2.1 Direct Scraping & Public Keyword Pages Tested

1. **`https://www.instagram.com/robots.txt`** (checked directly via HTTP GET):
   - Explicitly states: `# Notice: Collection of data on Instagram through automated means is prohibited unless you have express written permission from Instagram`.
   - Disallows `/ajax/`, `/publicapi/`, `/query/`, `/direct/`, `/accounts/login/*?next=` for crawlers.
2. **`https://www.instagram.com/popular/interstellarscenepack/`** (tested directly via HTTP GET):
   - Returned **HTTP 200** (`619,976` bytes), `<title>Instagram</title>`, **0 post/reel shortcodes**, and a login-gated React/SPA shell.
   - Confirms that an HTTP 200 on Instagram public web routes does **not** yield media results for automated HTTP clients.
3. **Open-source unofficial libraries (`instaloader`, `instagrapi`)**:
   - `instagrapi` mimics Instagram's private mobile API and requires account login, device fingerprinting, and often triggers `ChallengeRequired`, `LoginRequired`, or account bans.
   - `instaloader` hashtag scraping (`#hashtag`) requires an authenticated Instagram session and frequently breaks with `401`/`429` due to internal GraphQL changes.
   - **Decision:** Rejected. Violates Instagram ToS / `robots.txt` and relies on unauthorized private endpoints or account credentials.

### 2.2 Permitted Instagram Retrieval Options Evaluated

| Option | Mechanism | Free Tier / Quota | Requirements & Limitations | Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **Meta Instagram Hashtag Search API** | `GET /ig_hashtag_search` + `/{id}/top_media` & `/{id}/recent_media` | Free via Meta Graph API | Requires Business/Creator IG account + Meta App Review (`Instagram Public Content Access` + `instagram_basic`). Hard cap of **30 unique hashtags per rolling 7-day window**. | **Supported Adapter** (`meta_graph`), but impractical as the sole provider for arbitrary user searches due to the 30-hashtag/7-day ceiling and App Review barrier. |
| **Serper API** (Google SERP JSON) | `POST https://google.serper.dev/search` with `site:instagram.com/reel/` and `site:instagram.com/p/` | **2,500 free queries** on signup (no card required) | Covers only publicly Google-indexed posts/reels; does not cover unindexed or logged-in-only posts. | **Primary Recommended Web Search Adapter** (`serper`). |
| **Tavily Search API** | `POST https://api.tavily.com/search` with `include_domains=["instagram.com"]` | **1,000 credits/month** free (no card required) | Indexed web coverage only; snippets vary in caption completeness. | **Supported Adapter** (`tavily`). |
| **Brave Search API** | `GET https://api.search.brave.com/res/v1/web/search` with `site:instagram.com/reel/` | **$5/month free credit** (~1,000 queries/month; card required) | Indexed web coverage only; Brave's index of Instagram `/p/` and `/reel/` pages is smaller than Google's. | **Supported Adapter** (`brave`). |
| **Google Custom Search JSON API** | `customsearch.googleapis.com` | 100/day free | **Closed to new customers** and officially scheduled for **discontinuation on January 1, 2027**. | **Not used** due to deprecation and closure to new projects. |

### 2.3 Selected Instagram Architecture

SceneFinder implements an **interchangeable Instagram provider interface** (`app/providers/instagram.py` + `app/providers/web_search.py`) supporting:
1. **Official Meta Graph Hashtag Search Provider** (`meta_graph`)
2. **Documented Web Search Providers** (`serper`, `tavily`, `brave`) using targeted `site:instagram.com/reel/`, `site:instagram.com/p/`, and hashtag queries, with strict URL permalink validation rejecting profiles, `/explore/tags/`, `/popular/`, and non-post/reel URLs.
3. **`auto` mode**: selects the best configured provider based on available `.env` credentials (`meta_graph` -> `serper` -> `tavily` -> `brave`).
4. **Actionable Fallback**: When no Instagram provider credentials are configured, the backend returns `status="missing_credentials"` with exact setup instructions and separately provides optional **Manual Instagram Search Aid** links (clearly separated from `results` so search pages are never disguised as discovered scenepacks).

---

## 3. YouTube Retrieval Investigation

- **Primary Provider:** Official **YouTube Data API v3** (`search.list` + batched `videos.list`).
- **Quota Update (June 2026):** Google transitioned `search.list` to a dedicated quota bucket:
  - `search.list`: **1 unit per call**, default bucket limit **100 calls/day** per Google Cloud project (up from the legacy 100 units out of 10,000, but strictly capped at 100 searches/day by default).
  - `videos.list`: **1 unit per call** (up to 50 video IDs per batch) from the general 10,000-unit/day pool.
- **Design Impact:**
  - Limit `YOUTUBE_MAX_QUERIES_PER_SEARCH` (default `2`) so each user search uses at most 2 `search.list` calls + 1 batched `videos.list` call (and `0` calls on SQLite cache hits).
  - Do not automatically exclude Shorts (`videoDuration` is left unrestricted so short-form scenepacks are discoverable).
  - Treat `contentDetails.definition == "hd"` strictly as YouTube's HD/SD flag, and treat `"4K"` / `"1080p"` / `"no watermark"` in titles/descriptions strictly as **creator-reported claims**.
