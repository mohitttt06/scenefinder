"""Request budget accounting, daily global quota guard, and sliding-window rate limiter."""

import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from app.config import Settings
from app.models_v2 import RequestBudgetSummary


def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class DailyQuotaTracker:
    """SQLite-backed daily upstream quota tracker preventing public quota exhaustion."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._initialized = False
        self._lock = threading.Lock()

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self.db_path), timeout=5.0) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_quota_usage (
                    quota_date TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (quota_date, provider)
                )
                """
            )
            conn.commit()
        self._initialized = True

    def get_used(self, provider: str) -> int:
        with self._lock:
            self._ensure_init()
            today = _today_utc()
            with sqlite3.connect(str(self.db_path), timeout=5.0) as conn:
                row = conn.execute(
                    "SELECT used_count FROM daily_quota_usage WHERE quota_date = ? AND provider = ?",
                    (today, provider),
                ).fetchone()
                return int(row[0]) if row else 0

    def increment(self, provider: str, amount: int = 1) -> int:
        if amount <= 0:
            return self.get_used(provider)
        with self._lock:
            self._ensure_init()
            today = _today_utc()
            with sqlite3.connect(str(self.db_path), timeout=5.0) as conn:
                conn.execute(
                    """
                    INSERT INTO daily_quota_usage (quota_date, provider, used_count)
                    VALUES (?, ?, ?)
                    ON CONFLICT(quota_date, provider) DO UPDATE SET
                        used_count = used_count + excluded.used_count
                    """,
                    (today, provider, amount),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT used_count FROM daily_quota_usage WHERE quota_date = ? AND provider = ?",
                    (today, provider),
                ).fetchone()
                return int(row[0]) if row else amount

    def decrement(self, provider: str, amount: int = 1) -> int:
        if amount <= 0:
            return self.get_used(provider)
        with self._lock:
            self._ensure_init()
            today = _today_utc()
            with sqlite3.connect(str(self.db_path), timeout=5.0) as conn:
                conn.execute(
                    """
                    UPDATE daily_quota_usage
                    SET used_count = MAX(0, used_count - ?)
                    WHERE quota_date = ? AND provider = ?
                    """,
                    (amount, today, provider),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT used_count FROM daily_quota_usage WHERE quota_date = ? AND provider = ?",
                    (today, provider),
                ).fetchone()
                return int(row[0]) if row else 0


class SlidingWindowRateLimiter:
    """In-memory rate limiter protecting public V2 endpoints from burst abuse."""

    def __init__(self, max_requests_per_minute: int = 30) -> None:
        self.max_requests = max(1, max_requests_per_minute)
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client_key: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            bucket = self._hits.setdefault(client_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False
            bucket.append(now)
            return True


class RequestBudget:
    """Tracks per-search budgets, reserved section pools, daily limits, and upstream rate limits."""

    def __init__(
        self,
        settings: Settings,
        daily_tracker: DailyQuotaTracker | None = None,
        *,
        youtube_limit: int | None = None,
        serper_limit: int | None = None,
    ) -> None:
        self.settings = settings
        self.daily_tracker = daily_tracker
        self.youtube_limit = (
            youtube_limit if youtube_limit is not None else settings.v2_initial_youtube_budget
        )
        self.serper_limit = (
            serper_limit if serper_limit is not None else settings.v2_initial_serper_budget
        )

        self.tmdb_requests = 0
        self.gemini_requests = 0
        self.youtube_search_requests = 0
        self.youtube_video_detail_requests = 0
        self.serper_requests = 0

        self.upstream_youtube_exhausted = False
        self.upstream_serper_exhausted = False
        self._lock = threading.Lock()

    def mark_upstream_youtube_exhausted(self) -> None:
        with self._lock:
            self.upstream_youtube_exhausted = True

    def mark_upstream_serper_exhausted(self) -> None:
        with self._lock:
            self.upstream_serper_exhausted = True

    def remaining_youtube(self, *, max_total: int | None = None) -> int:
        with self._lock:
            if self.upstream_youtube_exhausted:
                return 0
            cap = self.youtube_limit if max_total is None else min(self.youtube_limit, max_total)
            search_rem = max(0, cap - self.youtube_search_requests)
            if self.daily_tracker is not None:
                daily_used = self.daily_tracker.get_used("youtube_search")
                daily_rem = max(0, self.settings.v2_daily_youtube_limit - daily_used)
                return min(search_rem, daily_rem)
            return search_rem

    def remaining_serper(self, *, max_total: int | None = None) -> int:
        with self._lock:
            if self.upstream_serper_exhausted:
                return 0
            cap = self.serper_limit if max_total is None else min(self.serper_limit, max_total)
            search_rem = max(0, cap - self.serper_requests)
            if self.daily_tracker is not None:
                daily_used = self.daily_tracker.get_used("serper")
                daily_rem = max(0, self.settings.v2_daily_serper_limit - daily_used)
                return min(search_rem, daily_rem)
            return search_rem

    def can_spend_youtube(self, calls: int = 1, *, max_total: int | None = None) -> bool:
        return self.remaining_youtube(max_total=max_total) >= calls

    def can_spend_serper(self, calls: int = 1, *, max_total: int | None = None) -> bool:
        return self.remaining_serper(max_total=max_total) >= calls

    def reserve_youtube(self, calls: int = 1, *, max_total: int | None = None) -> bool:
        """Atomically reserve YouTube search quota before awaiting upstream calls."""
        with self._lock:
            if self.upstream_youtube_exhausted:
                return False
            cap = self.youtube_limit if max_total is None else min(self.youtube_limit, max_total)
            if self.youtube_search_requests + calls > cap:
                return False
            if self.daily_tracker is not None:
                if (
                    self.daily_tracker.get_used("youtube_search") + calls
                    > self.settings.v2_daily_youtube_limit
                ):
                    return False
                self.daily_tracker.increment("youtube_search", calls)
            self.youtube_search_requests += calls
            return True

    def reserve_serper(self, calls: int = 1, *, max_total: int | None = None) -> bool:
        """Atomically reserve Serper quota before awaiting upstream calls."""
        with self._lock:
            if self.upstream_serper_exhausted:
                return False
            cap = self.serper_limit if max_total is None else min(self.serper_limit, max_total)
            if self.serper_requests + calls > cap:
                return False
            if self.daily_tracker is not None:
                if (
                    self.daily_tracker.get_used("serper") + calls
                    > self.settings.v2_daily_serper_limit
                ):
                    return False
                self.daily_tracker.increment("serper", calls)
            self.serper_requests += calls
            return True

    def refund_youtube(self, calls: int = 1) -> None:
        if calls <= 0:
            return
        with self._lock:
            refunded = min(self.youtube_search_requests, calls)
            self.youtube_search_requests -= refunded
            if refunded > 0 and self.daily_tracker is not None:
                self.daily_tracker.decrement("youtube_search", refunded)

    def refund_serper(self, calls: int = 1) -> None:
        if calls <= 0:
            return
        with self._lock:
            refunded = min(self.serper_requests, calls)
            self.serper_requests -= refunded
            if refunded > 0 and self.daily_tracker is not None:
                self.daily_tracker.decrement("serper", refunded)

    def youtube_exhaustion_source(
        self,
    ) -> Literal["none", "search_budget", "daily_limit", "upstream_provider"]:
        if self.upstream_youtube_exhausted:
            return "upstream_provider"
        if self.daily_tracker is not None:
            if self.daily_tracker.get_used("youtube_search") >= self.settings.v2_daily_youtube_limit:
                return "daily_limit"
        if self.youtube_search_requests >= self.youtube_limit:
            return "search_budget"
        return "none"

    def serper_exhaustion_source(
        self,
    ) -> Literal["none", "search_budget", "daily_limit", "upstream_provider"]:
        if self.upstream_serper_exhausted:
            return "upstream_provider"
        if self.daily_tracker is not None:
            if self.daily_tracker.get_used("serper") >= self.settings.v2_daily_serper_limit:
                return "daily_limit"
        if self.serper_requests >= self.serper_limit:
            return "search_budget"
        return "none"

    def youtube_exhaustion_message(self, section_cap_reached: bool = False) -> str:
        src = self.youtube_exhaustion_source()
        if src == "upstream_provider":
            return "YouTube Data API v3 daily project quota exceeded upstream."
        if src == "daily_limit":
            used = self.daily_tracker.get_used("youtube_search") if self.daily_tracker else 0
            return (
                f"Daily app YouTube quota cap reached ({used}/{self.settings.v2_daily_youtube_limit}); "
                "try later or increase V2_DAILY_YOUTUBE_LIMIT."
            )
        if src == "search_budget" or section_cap_reached:
            return (
                f"Per-search YouTube budget reached ({self.youtube_search_requests}/{self.youtube_limit}); "
                "click Search group to run with its own dedicated budget."
            )
        return "YouTube request budget exhausted."

    def serper_exhaustion_message(self, section_cap_reached: bool = False) -> str:
        src = self.serper_exhaustion_source()
        if src == "upstream_provider":
            return "Serper Instagram discovery rate limit or quota exceeded upstream."
        if src == "daily_limit":
            used = self.daily_tracker.get_used("serper") if self.daily_tracker else 0
            return (
                f"Daily app Serper quota cap reached ({used}/{self.settings.v2_daily_serper_limit}); "
                "try later or increase V2_DAILY_SERPER_LIMIT."
            )
        if src == "search_budget" or section_cap_reached:
            return (
                f"Per-search Serper budget reached ({self.serper_requests}/{self.serper_limit}); "
                "click Search group to run with its own dedicated budget."
            )
        return "Serper request budget exhausted."

    def record_tmdb(self, calls: int) -> None:
        self.tmdb_requests += max(0, calls)

    def record_gemini(self, calls: int) -> None:
        self.gemini_requests += max(0, calls)

    def record_youtube(self, search_calls: int, detail_calls: int = 0) -> None:
        with self._lock:
            if search_calls > 0:
                self.youtube_search_requests += search_calls
                if self.daily_tracker is not None:
                    self.daily_tracker.increment("youtube_search", search_calls)
            if detail_calls > 0:
                self.youtube_video_detail_requests += detail_calls

    def record_serper(self, calls: int) -> None:
        with self._lock:
            if calls > 0:
                self.serper_requests += calls
                if self.daily_tracker is not None:
                    self.daily_tracker.increment("serper", calls)

    def to_summary(self) -> RequestBudgetSummary:
        daily_yt = self.daily_tracker.get_used("youtube_search") if self.daily_tracker else 0
        daily_serp = self.daily_tracker.get_used("serper") if self.daily_tracker else 0
        yt_src = self.youtube_exhaustion_source()
        serp_src = self.serper_exhaustion_source()
        return RequestBudgetSummary(
            tmdb_requests=self.tmdb_requests,
            gemini_requests=self.gemini_requests,
            youtube_search_requests=self.youtube_search_requests,
            youtube_video_detail_requests=self.youtube_video_detail_requests,
            serper_requests=self.serper_requests,
            youtube_budget_limit=self.youtube_limit,
            serper_budget_limit=self.serper_limit,
            youtube_budget_exhausted=yt_src != "none",
            serper_budget_exhausted=serp_src != "none",
            youtube_exhaustion_source=yt_src,
            serper_exhaustion_source=serp_src,
            daily_youtube_used=daily_yt,
            daily_youtube_limit=self.settings.v2_daily_youtube_limit,
            daily_serper_used=daily_serp,
            daily_serper_limit=self.settings.v2_daily_serper_limit,
        )
