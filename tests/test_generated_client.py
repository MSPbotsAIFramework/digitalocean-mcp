"""GeneratedClient (spec-generated DigitalOcean API v2 tools): bearer auth, retry policy, default-off registration."""
import asyncio

import httpx
import pytest

from digitalocean_mcp.generated_client import GeneratedApiError, GeneratedClient
from digitalocean_mcp.tools.generated_ops import OPS


def _client(handler):
    return GeneratedClient("tok", transport=httpx.MockTransport(handler))


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def _fast(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", _fast)


def test_bearer_header_query_and_json_body():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={"ok": 1})

    out = _run(_client(h).request("POST", "/v2/x", params={"a": 1, "b": None}, json_body={"k": "v"}, headers={"Idempotency-Key": "z"}))
    assert out == {"ok": 1}
    assert seen[0].headers["authorization"] == "Bearer tok" and seen[0].headers["idempotency-key"] == "z"
    assert seen[0].url.host == "api.digitalocean.com" and seen[0].url.params["a"] == "1" and "b" not in seen[0].url.params


def test_write_5xx_not_retried_but_429_is():
    calls = []

    def h500(req):
        calls.append(1)
        return httpx.Response(500, json={"message": "boom"})

    with pytest.raises(GeneratedApiError) as e:
        _run(_client(h500).request("POST", "/v2/x", json_body={}))
    assert e.value.status_code == 500 and len(calls) == 1 and "boom" in str(e.value)
    calls.clear()
    with pytest.raises(GeneratedApiError):
        _run(_client(h500).request("DELETE", "/v2/x"))
    assert len(calls) == 1
    calls.clear()
    with pytest.raises(GeneratedApiError):
        _run(_client(h500).request("GET", "/v2/x"))
    assert len(calls) == 5  # initial + 4 retries (reads only)
    n = []

    def h429(req):
        n.append(1)
        return httpx.Response(429 if len(n) == 1 else 200, headers={"Retry-After": "1"} if len(n) == 1 else {}, json={"v": 1})

    assert _run(_client(h429).request("PUT", "/v2/x", json_body={})) == {"v": 1} and len(n) == 2


def test_204_and_text_bodies():
    assert _run(_client(lambda r: httpx.Response(204)).request("DELETE", "/v2/x")) is None
    assert _run(_client(lambda r: httpx.Response(200, text="plain")).request("GET", "/v2/x")) == "plain"


def test_form_and_text_bodies_are_sent():
    seen = []

    def h(req):
        seen.append(req)
        return httpx.Response(200, json={})

    _run(_client(h).request("POST", "/v2/x", form_body={"k": "v"}))
    assert dict(httpx.QueryParams(seen[0].content.decode())) == {"k": "v"}
    _run(_client(h).request("POST", "/v2/x", content="<x/>", content_type="application/xml"))
    assert seen[1].content == b"<x/>" and seen[1].headers["content-type"] == "application/xml"


def test_every_path_placeholder_has_a_path_param():
    import re

    for o in OPS:
        need = set(re.findall(r"\{([^}]+)\}", o["path"]))
        have = {p["wire"] for p in o["params"] if p["loc"] == "path"}
        assert need == have, (o["name"], need ^ have)


def test_all_generated_tools_gated_and_unique():
    assert len({o["name"] for o in OPS}) == len(OPS)
    assert all(len(o["name"]) <= 64 for o in OPS)


def _names(mcp):
    return {t.name for t in mcp._tool_manager.list_tools()} if hasattr(mcp, "_tool_manager") and hasattr(mcp._tool_manager, "list_tools") else set(_run(mcp.get_tools()))


def test_generated_tools_not_registered_without_grant_gate():
    from digitalocean_mcp.server import build_fastmcp

    names = _names(build_fastmcp())
    assert not any(o["name"] in names for o in OPS)
    names2 = _names(build_fastmcp(check_grant=lambda n: False))
    assert all(o["name"] in names2 for o in OPS if o["cls"] == "read")  # only plain reads are registered (SERVED)
    assert not any(o["name"] in names2 for o in OPS if o["cls"] != "read")


def test_other_hosts_routed_by_path():
    hosts = []

    def h(req):
        hosts.append(req.url.host)
        return httpx.Response(200, json={})

    for path in ("/v2/apps", "/v1/chat/completions", "/v1/batches/b1", "/tools/invoke", "/approvals/a1", "/v1/consent", "/v1/signals/exports"):
        _run(_client(h).request("GET", path))
    assert hosts == ["api.digitalocean.com", "inference.do-ai.run", "inference.do-ai.run", "actions.do-ai.run",
                     "actions.do-ai.run", "api.digitalocean.com", "api.digitalocean.com"]

