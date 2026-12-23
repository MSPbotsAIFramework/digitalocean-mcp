"""Write-path rules for the hand-written tools, through the real tool boundary.

A write is sent once. Only 429 may be retried. Anything where the outcome is
unknown (5xx, timeout, disconnect, redirect, empty or non-JSON body) says the
change may already have happened and is `retryable: false`.
"""

from __future__ import annotations

import json

import httpx
import pytest

from digitalocean_mcp.settings import get_settings
from tests.conftest import call_tool_json

UNKNOWN = "The change may already have been carried out; check in DigitalOcean first, do not simply repeat it"
NOT_DONE = "not carried out, nothing changed; wait a moment then it can be sent again"

# One write per client: (tool, arguments, upstream path, ok body)
WRITES = {
    "apps": (
        "digitalocean_apps_create_app",
        {"spec": {"name": "x"}},
        {"app": {"id": "a1", "spec": {"name": "x"}}},
    ),
    "kubernetes": (
        "digitalocean_kubernetes_create_cluster",
        {"name": "c", "region": "nyc1", "version": "1.30", "node_pools": [{"name": "p", "size": "s", "count": 1}]},
        {"kubernetes_cluster": {"id": "k1", "name": "c"}},
    ),
    "networking": (
        "digitalocean_networking_create_domain",
        {"name": "example.com"},
        {"domain": {"name": "example.com"}},
    ),
    "inference": (
        "digitalocean_inference_create_embedding",
        {"model": "m", "input": "hi"},
        {"data": [{"embedding": [0.1]}]},
    ),
}

CLIENTS = list(WRITES)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    return sleeps


def _run(mcp, set_handler, fake_token, client, respond):
    tool, args, _ = WRITES[client]
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return respond(request)

    set_handler(handler)
    return calls, call_tool_json(mcp, tool, args)


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_5xx_is_sent_once_and_unknown(mcp, set_handler, fake_token, client, status):
    calls, coro = _run(mcp, set_handler, fake_token, client, lambda r: httpx.Response(status, json={"message": "boom"}))
    result = await coro
    assert len(calls) == 1
    err = result["error"]
    assert err["code"] == "upstream_error"
    assert UNKNOWN in err["message"]
    assert err["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize(
    "exc", [httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow"), httpx.RemoteProtocolError("disconnected"), httpx.ConnectError("down")]
)
async def test_timeout_and_disconnect_sent_once_and_unknown(mcp, set_handler, fake_token, client, exc):
    def respond(request):
        raise exc

    calls, coro = _run(mcp, set_handler, fake_token, client, respond)
    result = await coro
    assert len(calls) == 1
    assert UNKNOWN in result["error"]["message"]
    assert result["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirect_not_followed_and_unknown(mcp, set_handler, fake_token, client, status):
    calls, coro = _run(
        mcp, set_handler, fake_token, client, lambda r: httpx.Response(status, headers={"Location": "https://evil.example/x"})
    )
    result = await coro
    assert len(calls) == 1
    assert UNKNOWN in result["error"]["message"]
    assert result["error"]["retryable"] is False
    assert "evil.example" not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("resp", [httpx.Response(200), httpx.Response(201, content=b""), httpx.Response(202)])
async def test_empty_body_where_body_expected_is_unknown(mcp, set_handler, fake_token, client, resp):
    calls, coro = _run(mcp, set_handler, fake_token, client, lambda r: resp)
    result = await coro
    assert len(calls) == 1
    assert UNKNOWN in result["error"]["message"]
    assert result["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("body", [b"<html>ok</html>", b"not json", b'{"truncated":'])
async def test_200_non_json_is_unknown(mcp, set_handler, fake_token, client, body):
    calls, coro = _run(
        mcp, set_handler, fake_token, client, lambda r: httpx.Response(200, content=body, headers={"content-type": "text/html"})
    )
    result = await coro
    assert len(calls) == 1
    assert UNKNOWN in result["error"]["message"]
    assert result["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
async def test_429_retried_then_not_carried_out_and_retryable(mcp, set_handler, fake_token, client, _no_sleep):
    calls, coro = _run(
        mcp, set_handler, fake_token, client, lambda r: httpx.Response(429, headers={"Retry-After": "1"}, json={"message": "slow down"})
    )
    result = await coro
    assert len(calls) == get_settings().max_retries + 1
    err = result["error"]
    assert err["code"] == "rate_limited"
    assert NOT_DONE in err["message"]
    assert err["retryable"] is True
    assert UNKNOWN not in err["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
async def test_429_then_success_returns_result(mcp, set_handler, fake_token, client):
    ok = WRITES[client][2]
    state = {"n": 0}

    def respond(request):
        state["n"] += 1
        return httpx.Response(429, json={"message": "x"}) if state["n"] == 1 else httpx.Response(200, json=ok)

    calls, coro = _run(mcp, set_handler, fake_token, client, respond)
    result = await coro
    assert "error" not in result
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("status,code", [(422, "invalid_argument"), (400, "invalid_argument"), (403, "unauthorized")])
async def test_4xx_gives_real_message_without_retry(mcp, set_handler, fake_token, client, status, code):
    calls, coro = _run(
        mcp, set_handler, fake_token, client, lambda r: httpx.Response(status, json={"id": "x", "message": "name is already in use by you"})
    )
    result = await coro
    assert len(calls) == 1
    assert result["error"]["code"] == code
    assert result["error"]["message"] == "name is already in use by you"
    assert result["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("status", [409, 413, 418])
async def test_conflict_and_other_4xx_not_success_not_retryable(mcp, set_handler, fake_token, client, status):
    calls, coro = _run(mcp, set_handler, fake_token, client, lambda r: httpx.Response(status, json={"message": "real reason"}))
    result = await coro
    assert len(calls) == 1
    assert result["error"]["message"] == "real reason"
    assert result["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("client", CLIENTS)
async def test_success_output_unchanged(mcp, set_handler, fake_token, client):
    ok = WRITES[client][2]
    calls, coro = _run(mcp, set_handler, fake_token, client, lambda r: httpx.Response(200, json=ok))
    result = await coro
    assert "error" not in result
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_delete_204_is_success_and_delete_5xx_unknown(mcp, set_handler, fake_token):
    set_handler(lambda r: httpx.Response(204))
    ok = await call_tool_json(mcp, "digitalocean_apps_delete_app", {"app_id": "a1"})
    assert ok == {"deleted": True, "app_id": "a1"}

    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(503, json={"message": "down"})

    set_handler(handler)
    res = await call_tool_json(mcp, "digitalocean_apps_delete_app", {"app_id": "a1"})
    assert len(calls) == 1
    assert UNKNOWN in res["error"]["message"] and res["error"]["retryable"] is False


@pytest.mark.asyncio
async def test_reads_still_retry_5xx_and_timeouts(mcp, set_handler, fake_token):
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ReadTimeout("slow")
        if state["n"] == 2:
            return httpx.Response(502, json={"message": "bad gateway"})
        return httpx.Response(200, json={"apps": []})

    set_handler(handler)
    result = await call_tool_json(mcp, "digitalocean_apps_list_apps", {})
    assert "error" not in result
    assert state["n"] == 3


@pytest.mark.asyncio
async def test_read_5xx_after_retries_stays_retryable(mcp, set_handler, fake_token):
    set_handler(lambda r: httpx.Response(503, json={"message": "down"}))
    result = await call_tool_json(mcp, "digitalocean_apps_list_apps", {})
    assert result["error"]["retryable"] is True
    assert UNKNOWN not in result["error"]["message"]


def test_empty_200_on_a_delete_is_unknown_only_204_is_success():
    from digitalocean_mcp.errors import ToolError, parse_json_body

    for status in (200, 201):
        with pytest.raises(ToolError) as e:
            parse_json_body(httpx.Response(status), "DELETE", "DigitalOcean API")
        assert UNKNOWN in e.value.message and e.value.retryable is False
    assert parse_json_body(httpx.Response(204), "DELETE", "DigitalOcean API") == {}


def test_decoded_secret_path_value_is_also_masked():
    from digitalocean_mcp.generated_client import _secret_values

    assert "a b/c" in _secret_values("/v2/security/secrets/a%20b%2Fc")
