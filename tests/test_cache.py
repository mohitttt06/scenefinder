"""Unit tests for SQLite TTL caching and error non-caching rules."""

import time

from app.models import PlatformStatus
from app.storage.cache import SQLiteSearchCache


def test_cache_stores_success_and_expires(tmp_path):
    db_file = tmp_path / "cache.db"
    cache = SQLiteSearchCache(db_file, ttl_seconds=1)
    key = SQLiteSearchCache.make_key("youtube", "Interstellar", 10, "youtube_data_api_v3")

    stored = cache.set(key, "youtube", PlatformStatus.SUCCESS, {"status": "success", "results": []})
    assert stored is True
    assert cache.get(key) == {"status": "success", "results": []}

    time.sleep(1.15)
    assert cache.get(key) is None


def test_cache_refuses_transient_errors_and_missing_credentials(tmp_path):
    db_file = tmp_path / "cache.db"
    cache = SQLiteSearchCache(db_file, ttl_seconds=60)

    for bad_status in (
        PlatformStatus.MISSING_CREDENTIALS,
        PlatformStatus.RATE_LIMITED,
        PlatformStatus.TIMEOUT,
        PlatformStatus.PROVIDER_ERROR,
        PlatformStatus.ACCESS_RESTRICTED,
        PlatformStatus.PARTIAL_RESULTS,
    ):
        key = SQLiteSearchCache.make_key("instagram", "Breaking Bad", 10, "serper")
        assert cache.set(key, "instagram", bad_status, {"status": bad_status.value}) is False
        assert cache.get(key) is None
