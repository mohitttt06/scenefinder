"""Parameterized SQLite TTL cache for per-platform search responses."""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.models import PlatformStatus

CACHEABLE_STATUSES = frozenset({PlatformStatus.SUCCESS, PlatformStatus.NO_RESULTS})


class SQLiteSearchCache:
    """Lightweight SQLite cache with strict TTL expiration and parameterized queries."""

    def __init__(self, db_path: str | Path, ttl_seconds: int = 1800) -> None:
        self.db_path = Path(db_path)
        self.ttl_seconds = max(0, ttl_seconds)
        self._initialized = False

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS platform_search_cache (
                    cache_key TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cache_expires ON platform_search_cache (expires_at)"
            )
            conn.commit()
        self._initialized = True

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=5.0)

    @staticmethod
    def make_key(platform: str, normalized_query: str, max_results: int, provider: str) -> str:
        return f"v2:{platform}:{provider}:{max_results}:{normalized_query.casefold()}"

    @staticmethod
    def make_tmdb_key(query_or_id: str) -> str:
        return f"v2:tmdb:{query_or_id.casefold()}"

    @staticmethod
    def make_analysis_key(tmdb_id: int, media_type: str, model: str) -> str:
        return f"v4:analysis:{media_type}:{tmdb_id}:{model}"

    @staticmethod
    def make_context_key(
        scope: str,
        media_key: str,
        entity_id: str,
        platform: str,
        provider: str,
        max_results: int,
    ) -> str:
        return f"v2:{scope}:{media_key}:{entity_id}:{platform}:{provider}:{max_results}"

    def get(self, cache_key: str) -> dict[str, Any] | None:
        """Retrieve a non-expired cached payload, deleting expired entries."""
        if self.ttl_seconds <= 0:
            return None
        self._ensure_init()
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json, expires_at FROM platform_search_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row is None:
                return None
            payload_json, expires_at = row
            if float(expires_at) <= now:
                conn.execute(
                    "DELETE FROM platform_search_cache WHERE cache_key = ?",
                    (cache_key,),
                )
                conn.commit()
                return None
            try:
                data = json.loads(payload_json)
                return data if isinstance(data, dict) else None
            except ValueError:
                return None

    def set(
        self,
        cache_key: str,
        platform: str,
        status: PlatformStatus,
        payload: dict[str, Any],
        ttl_seconds: int | None = None,
    ) -> bool:
        """Store a cacheable platform payload with TTL expiration.

        Transient errors, rate limits, and missing-credential responses are never cached.
        """
        effective_ttl = self.ttl_seconds if ttl_seconds is None else max(0, ttl_seconds)
        if effective_ttl <= 0 or status not in CACHEABLE_STATUSES:
            return False
        return self._write_entry(cache_key, platform, payload, effective_ttl)

    def set_raw(
        self,
        cache_key: str,
        category: str,
        payload: dict[str, Any],
        ttl_seconds: int | None = None,
    ) -> bool:
        """Store a validated intelligence/metadata payload with explicit TTL."""
        effective_ttl = self.ttl_seconds if ttl_seconds is None else max(0, ttl_seconds)
        if effective_ttl <= 0:
            return False
        return self._write_entry(cache_key, category, payload, effective_ttl)

    def _write_entry(
        self,
        cache_key: str,
        platform: str,
        payload: dict[str, Any],
        ttl_seconds: int,
    ) -> bool:
        self._ensure_init()
        now = time.time()
        expires_at = now + ttl_seconds
        serialized = json.dumps(payload, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO platform_search_cache (cache_key, platform, payload_json, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (cache_key, platform, serialized, now, expires_at),
            )
            # Opportunistically purge expired rows
            conn.execute(
                "DELETE FROM platform_search_cache WHERE expires_at <= ?",
                (now,),
            )
            conn.commit()
        return True

    def clear(self) -> None:
        """Remove all cached entries."""
        self._ensure_init()
        with self._connect() as conn:
            conn.execute("DELETE FROM platform_search_cache")
            conn.commit()
