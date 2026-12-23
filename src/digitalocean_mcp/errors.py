"""Structured error envelope shared by every tool.

Per the vendor-mcp-development SOP section 4: tools never raise, they return
a JSON string. Errors use a fixed, finite code vocabulary so an Agent can
branch on `error.code` and decide whether to retry (`retryable`).
"""

from __future__ import annotations

import json
from typing import Literal

import httpx

ErrorCode = Literal[
    "not_configured",
    "unauthorized",
    "not_found",
    "invalid_argument",
    "rate_limited",
    "upstream_error",
]

# code -> default retryable flag, used when the caller does not override it.
_DEFAULT_RETRYABLE: dict[ErrorCode, bool] = {
    "not_configured": False,
    "unauthorized": False,
    "not_found": False,
    "invalid_argument": False,
    "rate_limited": True,
    "upstream_error": True,
}


def build_error(code: ErrorCode, message: str, retryable: bool | None = None) -> str:
    """Serialize a tool error into the SOP's compact JSON envelope.

    `message` must never contain the credential header value or a raw
    upstream response body that could carry tenant secrets.
    """
    payload = {
        "error": {
            "code": code,
            "message": message,
            "retryable": _DEFAULT_RETRYABLE[code] if retryable is None else retryable,
        }
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class ToolError(Exception):
    """Raised inside tool implementations, caught at the tool boundary and
    turned into `build_error(...)`. Never escapes to the MCP transport.
    """

    def __init__(self, code: ErrorCode, message: str, retryable: bool | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = _DEFAULT_RETRYABLE[code] if retryable is None else retryable

    def to_envelope(self) -> str:
        return build_error(self.code, self.message, self.retryable)


# ---------------------------------------------------------------------------
# Write-path rules shared by every upstream client.
#
# A write (POST/PUT/PATCH/DELETE) is sent once. Only a 429 may be retried,
# because DigitalOcean refused it before doing anything. Every other outcome
# where we cannot tell whether the change happened is reported as an unknown
# result with `retryable=False`, so the client and the tool envelope (which is
# built from `ToolError.retryable`) cannot disagree.
# ---------------------------------------------------------------------------

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

UNKNOWN_RESULT_MESSAGE = (
    "The change may already have been carried out; check in DigitalOcean first, "
    "do not simply repeat it."
)
NOT_CARRIED_OUT_MESSAGE = (
    "The change was not carried out, nothing changed; wait a moment then it can be sent again."
)


def is_write(method: str) -> bool:
    return method.upper() in WRITE_METHODS


def unknown_result(detail: str) -> ToolError:
    """Error for a write whose outcome is unknown. Never retryable."""
    return ToolError("upstream_error", f"{UNKNOWN_RESULT_MESSAGE} ({detail})", retryable=False)


def upstream_message(response: httpx.Response, default: str) -> str:
    """DigitalOcean's own `message` field, or `default`."""
    try:
        body = response.json()
    except ValueError:
        return default
    if isinstance(body, dict):
        message = body.get("message")
        if isinstance(message, str) and message:
            return message
    return default


def raise_for_response(response: httpx.Response, method: str, label: str) -> None:
    """Map a non-2xx response to a `ToolError`; return for 2xx.

    `label` is the client's name in messages, e.g. "DigitalOcean API".
    """
    code = response.status_code
    write = is_write(method)
    if 200 <= code < 300:
        return

    if 300 <= code < 400:
        if write:
            raise unknown_result(f"{label} answered with a redirect (HTTP {code}) that was not followed")
        raise ToolError(
            "upstream_error", f"{label} answered with a redirect (HTTP {code}) that was not followed", retryable=False
        )

    if code == 429:
        if write:
            raise ToolError("rate_limited", NOT_CARRIED_OUT_MESSAGE, retryable=True)
        raise ToolError("rate_limited", f"{label} rate limit exceeded; retry budget used up")

    if code in (401, 403):
        raise ToolError("unauthorized", upstream_message(response, "DigitalOcean API error"))

    if code == 404:
        raise ToolError("not_found", upstream_message(response, "Resource not found"))

    if code in (400, 422):
        raise ToolError("invalid_argument", upstream_message(response, "DigitalOcean API error"))

    if code == 409:
        # A real state collision, not a blip: never retry it.
        raise ToolError(
            "upstream_error", upstream_message(response, f"{label} reported a conflict"), retryable=False
        )

    if code >= 500:
        message = upstream_message(response, f"{label} server error")
        if write:
            raise unknown_result(f"HTTP {code}: {message}")
        raise ToolError("upstream_error", message)

    # Any other status (other 4xx, 1xx): the request was not accepted.
    if write and code < 400:
        raise unknown_result(f"unexpected HTTP {code}")
    raise ToolError(
        "upstream_error", upstream_message(response, f"{label} rejected the request (HTTP {code})"), retryable=False
    )


def parse_json_body(response: httpx.Response, method: str, label: str) -> dict:
    """Parse a 2xx body. Raises `raise_for_response` errors first.

    For a write, an empty body (other than 204) or a body
    that is not JSON means the outcome is unknown.
    """
    raise_for_response(response, method, label)
    write = is_write(method)

    if response.status_code == 204 or not response.content:
        if write and response.status_code != 204:
            raise unknown_result(f"{label} returned an empty response (HTTP {response.status_code})")
        return {}

    try:
        return response.json()
    except ValueError as exc:
        if write:
            raise unknown_result(f"{label} returned a non-JSON response (HTTP {response.status_code})") from exc
        raise ToolError("upstream_error", f"{label} returned a non-JSON response: {exc}") from exc


def should_retry(method: str, status_code: int | None, attempt: int, max_retries: int) -> bool:
    """Whether a failed attempt may be repeated. `status_code` None = no response.

    Reads retry on 429/5xx and transport errors. Writes retry only on 429.
    """
    if attempt > max_retries:
        return False
    if is_write(method):
        return status_code == 429
    return status_code is None or status_code in (429, 500, 502, 503, 504)


def transport_error(method: str, message: str) -> ToolError:
    """Error for a timeout / dropped connection after the retry rules are spent."""
    if is_write(method):
        return unknown_result(message)
    return ToolError("upstream_error", message)
