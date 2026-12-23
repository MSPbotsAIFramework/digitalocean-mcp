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
    assert all(o["name"] in names2 for o in OPS)  # all four classes are served, each behind the explicit grant


def test_other_hosts_routed_by_path():
    hosts = []

    def h(req):
        hosts.append(req.url.host)
        return httpx.Response(200, json={})

    for path in ("/v2/apps", "/v1/chat/completions", "/v1/batches/b1", "/tools/invoke", "/approvals/a1", "/v1/consent", "/v1/signals/exports"):
        _run(_client(h).request("GET", path))
    assert hosts == ["api.digitalocean.com", "inference.do-ai.run", "inference.do-ai.run", "actions.do-ai.run",
                     "actions.do-ai.run", "api.digitalocean.com", "api.digitalocean.com"]



def _calls(status=None, **kw):
    n = []

    def h(req):
        n.append(req)
        if status is None:
            raise kw["exc"]
        return httpx.Response(status, **kw)

    return n, h


@pytest.mark.parametrize("status", [500, 502, 503])
def test_change_5xx_sent_once(status):
    n, h = _calls(status, json={"message": "x"})
    for method, kw in (("POST", {}), ("GET", {"side_effect": True})):
        n.clear()
        with pytest.raises(GeneratedApiError) as e:
            _run(_client(h).request(method, "/v2/x", **kw))
        assert e.value.status_code == status and len(n) == 1


def test_redirect_not_followed_and_not_success():
    n, h = _calls(302, headers={"Location": "https://evil.example/x"})
    with pytest.raises(GeneratedApiError) as e:
        _run(_client(h).request("POST", "/v2/x", json_body={}))
    assert e.value.status_code == 302 and len(n) == 1 and "evil" not in str(e.value)


@pytest.mark.parametrize("exc", [httpx.ReadTimeout("t"), httpx.WriteTimeout("t"), httpx.ConnectError("c"),
                                 httpx.ReadError("r"), httpx.RemoteProtocolError("p")])
def test_change_network_errors_propagate_once(exc):
    n, h = _calls(None, exc=exc)
    with pytest.raises(httpx.HTTPError):
        _run(_client(h).request("DELETE", "/v2/x"))
    assert len(n) == 1


def test_get_network_error_retried_but_side_effect_get_not():
    n, h = _calls(None, exc=httpx.ReadTimeout("t"))
    with pytest.raises(httpx.HTTPError):
        _run(_client(h).request("GET", "/v2/x"))
    assert len(n) == 5
    n.clear()
    with pytest.raises(httpx.HTTPError):
        _run(_client(h).request("GET", "/v2/x", side_effect=True))
    assert len(n) == 1


@pytest.mark.parametrize("status", [200, 201, 202])
def test_change_empty_body_is_unknown(status):
    with pytest.raises(GeneratedApiError) as e:
        _run(_client(lambda r: httpx.Response(status)).request("POST", "/v2/x", json_body={}))
    assert e.value.status_code == status
    assert _run(_client(lambda r: httpx.Response(status)).request("GET", "/v2/x")) is None


def test_change_non_json_200_is_unknown_not_text():
    with pytest.raises(GeneratedApiError):
        _run(_client(lambda r: httpx.Response(200, text="<html>ok</html>")).request("PUT", "/v2/x", json_body={}))
    with pytest.raises(GeneratedApiError):
        _run(_client(lambda r: httpx.Response(200, text="ok")).request("GET", "/v2/x", side_effect=True))
    assert _run(_client(lambda r: httpx.Response(200, json={"a": 1})).request("POST", "/v2/x", json_body={})) == {"a": 1}


def test_429_exhausted_raises_429_after_retries():
    n, h = _calls(429, headers={"Retry-After": "1"}, json={"message": "slow"})
    with pytest.raises(GeneratedApiError) as e:
        _run(_client(h).request("POST", "/v2/x", json_body={}))
    assert e.value.status_code == 429 and len(n) == 5


def test_422_carries_vendor_message():
    n, h = _calls(422, json={"id": "unprocessable_entity", "message": "name is required"})
    with pytest.raises(GeneratedApiError) as e:
        _run(_client(h).request("POST", "/v2/x", json_body={}))
    assert e.value.status_code == 422 and str(e.value) == "name is required" and len(n) == 1


def test_get_retried_on_503_and_text_returned():
    n, h = _calls(503, json={"message": "down"})
    with pytest.raises(GeneratedApiError):
        _run(_client(h).request("GET", "/v2/x"))
    assert len(n) == 5
    assert _run(_client(lambda r: httpx.Response(200, text="plain")).request("GET", "/v2/x")) == "plain"


def test_secret_path_masked_in_errors_and_helper():
    from digitalocean_mcp.generated_client import mask_path

    assert mask_path("/v2/security/secrets/s3cr3t/restore") == "/v2/security/secrets/***/restore"
    assert mask_path("/v2/apps/abc") == "/v2/apps/abc"
    n, h = _calls(404, json={"message": "secret s3cr3t not found"})
    with pytest.raises(GeneratedApiError) as e:
        _run(_client(h).request("DELETE", "/v2/security/secrets/s3cr3t"))
    assert "s3cr3t" not in str(e.value) and "api.digitalocean.com" not in str(e.value) and "tok" not in str(e.value).split()


def test_no_redirect_following_configured():
    n, h = _calls(301, headers={"Location": "/v2/y"})
    with pytest.raises(GeneratedApiError):
        _run(_client(h).request("GET", "/v2/x"))
    assert len(n) == 1
