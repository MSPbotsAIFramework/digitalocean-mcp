"""HTTP adapter for the spec-generated DigitalOcean API v2 tools (tools/generated.py).

Returns only the response body. One request-scoped instance per tool call, built from the caller's own
token; nothing is cached across tenants. Retry policy: HTTP 429 is retried for every method (the request
was not processed); 5xx and network errors are retried for plain GETs only. A change (non-GET or
side_effect) is sent once; 3xx, 5xx, empty or non-JSON 2xx and network errors raise (outcome unknown).
Non-JSON bodies of plain GETs come back as text. Secret path segments are never put in errors. Failures raise GeneratedApiError (carries the HTTP status for the shared error envelope).
"""
import asyncio
import json
import urllib.parse
import re

import httpx

from digitalocean_mcp import telemetry  # noqa: F401  (quiets the httpx request log, which carries full URLs)

MAX_RETRIES = 4
MAX_WAIT_SECONDS = 30.0
DEFAULT_BASE_URL = "https://api.digitalocean.com"
# Operations the public spec serves from other hosts (same bearer token), by path prefix.
_OTHER_HOSTS = [('^/(tools|code/execute|approvals)', 'https://actions.do-ai.run'), ('^/v1/(chat/completions|messages|embeddings|images/generations|models|systemone|responses|async-invoke|audio/speech|videos|batches)', 'https://inference.do-ai.run')]


class GeneratedApiError(Exception):
    """Upstream HTTP failure for spec-generated tools; carries the status code for the error envelope."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


# Path segments that are secrets themselves (not ids): the value after these segments.
_SECRET_SEGMENTS = ("secrets",)


def mask_path(path: str) -> str:
    """The path with secret-valued segments replaced by ***, safe to log or put in an error."""
    parts = path.split("?", 1)[0].split("/")
    for i, seg in enumerate(parts[:-1]):
        if seg in _SECRET_SEGMENTS and parts[i + 1]:
            parts[i + 1] = "***"
    return "/".join(parts)


def _secret_values(path: str) -> list[str]:
    parts = path.split("?", 1)[0].split("/")
    raw = [parts[i + 1] for i, seg in enumerate(parts[:-1]) if seg in _SECRET_SEGMENTS and parts[i + 1]]
    return raw + [u for u in (urllib.parse.unquote(v) for v in raw) if u not in raw]


def _backoff(attempt: int) -> float:
    return min(2.0 ** (attempt - 1), MAX_WAIT_SECONDS)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, min(float(value), MAX_WAIT_SECONDS))
    except ValueError:
        return None


def _message(response: httpx.Response, secrets: list[str] | None = None) -> str:
    text = _raw_message(response)
    for value in secrets or []:
        text = text.replace(value, "***")
    return text[:500]


def _raw_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("message", "error", "detail"):
            if isinstance(body.get(key), str) and body[key]:
                return body[key]
    return f"DigitalOcean API returned HTTP {response.status_code}"


def _base_for(path: str, default: str) -> str:
    for pattern, host in _OTHER_HOSTS:
        if re.match(pattern, path):
            return host
    return default


class GeneratedClient:
    def __init__(self, token: str, base_url: str = DEFAULT_BASE_URL, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._token = token
        self._base_url = base_url.rstrip("/")
        self._transport = transport

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | list | None = None,
        form_body: dict | None = None,
        multipart_body: dict | None = None,
        content: str | bytes | None = None,
        content_type: str | None = None,
        headers: dict | None = None,
        **_unused,
    ):
        if not path.startswith("/"):
            raise GeneratedApiError(400, "Invalid path")
        call_headers = {"Accept": "application/json", **(headers or {}), "Authorization": f"Bearer {self._token}"}
        if content is not None and content_type:
            call_headers["Content-Type"] = content_type
        change = method.upper() != "GET" or bool(_unused.get("side_effect"))
        secrets = _secret_values(path)
        files = {str(k): (None, v if isinstance(v, str) else json.dumps(v)) for k, v in multipart_body.items()} if multipart_body else None
        timeout = httpx.Timeout(connect=5.0, read=60.0, write=30.0, pool=30.0)
        base = _base_for(path, self._base_url)
        async with httpx.AsyncClient(base_url=base, timeout=timeout, follow_redirects=False, transport=self._transport) as client:
            attempt = 0
            while True:
                attempt += 1
                try:
                    response = await client.request(
                        method, path, params={k: v for k, v in (params or {}).items() if v is not None} or None,
                        json=json_body, data=form_body or None, files=files, content=content, headers=call_headers,
                    )
                except httpx.HTTPError as exc:
                    # A change is never resent: the caller maps the error to "result unknown".
                    retryable = isinstance(exc, (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout))
                    if not change and method == "GET" and retryable and attempt <= MAX_RETRIES:
                        await asyncio.sleep(_backoff(attempt))
                        continue
                    raise
                status = response.status_code
                if status < 300:
                    if status == 204:
                        return None
                    if not response.content:
                        if change:
                            raise GeneratedApiError(status, "The API answered with an empty body.")
                        return None
                    try:
                        return response.json()
                    except ValueError:
                        if change:
                            raise GeneratedApiError(status, "The API answered with a body that is not JSON.") from None
                        return response.text[:20000]
                if status < 400:  # redirects are never followed
                    raise GeneratedApiError(status, f"The API answered with a redirect (HTTP {status}).")
                retry = status == 429 or (not change and status >= 500)
                if retry and attempt <= MAX_RETRIES:
                    delay = _retry_after(response)
                    await asyncio.sleep(delay if delay is not None else _backoff(attempt))
                    continue
                raise GeneratedApiError(status, _message(response, secrets))
