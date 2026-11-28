"""Resilient HTTP client with retries, exponential backoff, and rate-limit handling."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import requests

logger = logging.getLogger("copilot.http")

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class CollectorError(RuntimeError):
    """Raised when a collector fails to fetch or parse a source."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class HttpClient:
    """Thin wrapper over requests.Session with retry/backoff and timeout enforcement."""

    def __init__(
        self,
        timeout_seconds: int = 15,
        max_retries: int = 3,
        backoff_seconds: float = 1.5,
        user_agent: str = "JobCopilot/0.1 (+local personal job tracker)",
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.sleep_fn = sleep_fn
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", user_agent)
        self.session.headers.setdefault("Accept", "application/json, text/html, application/xml;q=0.9")

    def get(self, url: str, headers: dict[str, str] | None = None) -> requests.Response:
        """Perform an HTTP GET with bounded retries on transient errors."""
        last_exc: Exception | None = None
        total_attempts = self.max_retries + 1

        for attempt in range(total_attempts):
            try:
                response = self.session.get(
                    url, timeout=self.timeout_seconds, headers=headers
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = self.backoff_seconds * (2**attempt)
                    logger.warning(
                        "Request error fetching %s (attempt %d/%d): %s; retrying in %.1fs",
                        url,
                        attempt + 1,
                        total_attempts,
                        exc,
                        delay,
                    )
                    self.sleep_fn(delay)
                    continue
                raise CollectorError(
                    f"Network error fetching {url} after {total_attempts} attempts: {exc}"
                ) from exc

            status = response.status_code
            if 200 <= status < 300:
                return response

            if status in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                retry_after = response.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = min(float(retry_after), 60.0)
                else:
                    delay = self.backoff_seconds * (2**attempt)
                logger.warning(
                    "HTTP %d from %s (attempt %d/%d); retrying in %.1fs",
                    status,
                    url,
                    attempt + 1,
                    total_attempts,
                    delay,
                )
                self.sleep_fn(delay)
                continue

            snippet = (response.text or "").strip().replace("\n", " ")[:180]
            raise CollectorError(
                f"HTTP {status} from {url}: {snippet or 'empty response'}",
                status_code=status,
            )

        raise CollectorError(f"Failed fetching {url}: {last_exc}")

    def get_json(self, url: str) -> Any:
        response = self.get(url, headers={"Accept": "application/json"})
        try:
            return response.json()
        except ValueError as exc:
            raise CollectorError(f"Invalid JSON from {url}: {exc}") from exc

    def get_text(self, url: str) -> str:
        response = self.get(url)
        return response.text
