"""Base provider types, HTTP retry helper, and common error mapping."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Generic, TypeVar

import httpx

from app.models import PlatformStatus

T = TypeVar("T")


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ProviderFetchResult(Generic[T]):
    """Outcome of executing a platform provider."""

    status: PlatformStatus
    provider: str
    items: list[T] = field(default_factory=list)
    message: str | None = None
    warnings: list[str] = field(default_factory=list)
    queries_executed: list[str] = field(default_factory=list)
    hashtags_used: list[str] = field(default_factory=list)
    raw_count: int = 0
    execution_time_ms: float = 0.0


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse numeric Retry-After seconds header safely."""
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
        return seconds if seconds >= 0 else None
    except ValueError:
        return None


async def request_json_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    max_retries: int = 2,
    max_retry_wait: float = 4.0,
) -> tuple[int | None, dict[str, Any] | None, PlatformStatus | None, str | None]:
    """Execute an async HTTP request with bounded retries and Retry-After handling.

    Returns (http_status, parsed_json, error_status, error_message).
    """
    last_error_status: PlatformStatus = PlatformStatus.PROVIDER_ERROR
    last_error_msg: str = "Upstream provider request failed."

    for attempt in range(max_retries + 1):
        try:
            response = await client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
            )
        except httpx.TimeoutException:
            last_error_status = PlatformStatus.TIMEOUT
            last_error_msg = "Upstream request timed out."
            if attempt < max_retries:
                await asyncio.sleep(0.4 * (attempt + 1))
                continue
            return None, None, last_error_status, last_error_msg
        except httpx.HTTPError as exc:
            last_error_status = PlatformStatus.PROVIDER_ERROR
            last_error_msg = f"Network error while contacting provider: {type(exc).__name__}."
            if attempt < max_retries:
                await asyncio.sleep(0.4 * (attempt + 1))
                continue
            return None, None, last_error_status, last_error_msg

        status_code = response.status_code

        if status_code == 429:
            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            if retry_after is not None and retry_after <= max_retry_wait and attempt < max_retries:
                await asyncio.sleep(retry_after)
                continue
            hint = f" Retry after {int(retry_after)}s." if retry_after else ""
            return status_code, None, PlatformStatus.RATE_LIMITED, f"Provider rate limit exceeded.{hint}"

        if status_code in (401, 403):
            try:
                err_payload = response.json()
            except ValueError:
                err_payload = None
            return status_code, err_payload, PlatformStatus.ACCESS_RESTRICTED, (
                f"Provider returned HTTP {status_code} (check API key, quota, or permissions)."
            )

        if 500 <= status_code < 600:
            last_error_status = PlatformStatus.PROVIDER_ERROR
            last_error_msg = f"Upstream provider server error (HTTP {status_code})."
            if attempt < max_retries:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            return status_code, None, last_error_status, last_error_msg

        if status_code >= 400:
            try:
                err_payload = response.json()
            except ValueError:
                err_payload = None
            return status_code, err_payload, PlatformStatus.PROVIDER_ERROR, (
                f"Upstream provider returned HTTP {status_code}."
            )

        try:
            payload = response.json()
        except ValueError:
            return status_code, None, PlatformStatus.PROVIDER_ERROR, (
                "Upstream provider returned malformed JSON."
            )

        if not isinstance(payload, dict):
            return status_code, None, PlatformStatus.PROVIDER_ERROR, (
                "Upstream provider returned unexpected JSON payload format."
            )

        return status_code, payload, None, None

    return None, None, last_error_status, last_error_msg
