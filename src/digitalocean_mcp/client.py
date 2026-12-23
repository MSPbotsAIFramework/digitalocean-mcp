"""Thin async client for DigitalOcean's App Platform API (`/v2/apps*`).

One instance is built per tool call from the request's own token (see
`middleware.get_api_token`); nothing here is shared across tenants except the
underlying `httpx.AsyncClient` connection pool, which carries no credentials
of its own — the `Authorization` header is attached per request.

Per SOP section 6, every attempt against the upstream API (including retried
ones) emits one `digitalocean_api_call` structured log line via
`telemetry.log_event` — method, path, status code (or a transport-level
`error_code` when the call never got a response), latency, and attempt
number. The `Authorization` header and the raw response body are never
logged (a response body can carry tenant secrets, e.g. an app spec's
`SECRET`-type environment variables).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from digitalocean_mcp.errors import (
    parse_json_body,
    should_retry,
    transport_error,
)
from digitalocean_mcp.settings import Settings
from digitalocean_mcp.telemetry import elapsed_ms, log_event

BASE_URL = "https://api.digitalocean.com"


class DigitalOceanClient:
    """Wraps one tenant's DigitalOcean API calls for the lifetime of one tool call."""

    def __init__(
        self,
        token: str,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(
                connect=settings.connect_timeout_seconds,
                read=settings.read_timeout_seconds,
                write=settings.read_timeout_seconds,
                pool=settings.connect_timeout_seconds,
            ),
            # Only ever set in tests: injects a httpx.MockTransport so unit
            # tests exercise the real request/retry/error-mapping code path
            # without a network call or a real DigitalOcean account.
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "DigitalOceanClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Issue one request with retry-with-backoff on 429/5xx.

        Raises `ToolError` with a code from the SOP's fixed vocabulary.
        Never raises a bare httpx/network exception to the caller.
        """
        attempt = 0
        while True:
            attempt += 1
            call_started = time.perf_counter()
            try:
                response = await self._client.request(method, path, params=params, json=json_body)
            except httpx.TimeoutException as exc:
                self._log_call(method, path, attempt, call_started, error_code="timeout")
                if not should_retry(method, None, attempt, self._settings.max_retries):
                    raise transport_error(method, f"DigitalOcean API request timed out: {exc}") from exc
                await asyncio.sleep(self._backoff_seconds(attempt))
                continue
            except httpx.HTTPError as exc:
                self._log_call(method, path, attempt, call_started, error_code="network_error")
                if not should_retry(method, None, attempt, self._settings.max_retries):
                    raise transport_error(method, f"DigitalOcean API request failed: {exc}") from exc
                await asyncio.sleep(self._backoff_seconds(attempt))
                continue

            if should_retry(method, response.status_code, attempt, self._settings.max_retries):
                self._log_call(method, path, attempt, call_started, status_code=response.status_code, retrying=True)
                await asyncio.sleep(self._wait_seconds(response, attempt))
                continue

            self._log_call(method, path, attempt, call_started, status_code=response.status_code)
            return self._to_result(response, method)

    @staticmethod
    def _log_call(
        method: str,
        path: str,
        attempt: int,
        started: float,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        retrying: bool = False,
    ) -> None:
        """Log one outbound DigitalOcean API attempt. Never the Authorization header or body."""
        log_event(
            "digitalocean_api_call",
            method=method,
            path=path,
            status_code=status_code,
            error_code=error_code,
            attempt=attempt,
            retrying=retrying,
            latency_ms=elapsed_ms(started),
        )

    def _backoff_seconds(self, attempt: int) -> float:
        return min(2.0 ** (attempt - 1), self._settings.max_retry_wait_seconds)

    def _wait_seconds(self, response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                return min(float(retry_after), self._settings.max_retry_wait_seconds)
            except ValueError:
                pass
        return self._backoff_seconds(attempt)

    def _to_result(self, response: httpx.Response, method: str = "GET") -> dict[str, Any]:
        return parse_json_body(response, method, "DigitalOcean API")
