# Copyright 2026 MSPbots.ai
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Generated tools ship switched off: listed and run only for requests that carry the explicit header.

Everything is offline: httpx.AsyncClient.send is replaced, nothing reaches the vendor.
"""
import asyncio
import json

import httpx
import pytest
from starlette.testclient import TestClient

from digitalocean_mcp import __main__ as entry
from digitalocean_mcp.server import build_app, build_fastmcp
from digitalocean_mcp.settings import get_settings
from digitalocean_mcp.tools import explicit
from digitalocean_mcp.tools.generated_ops import OPS

OPEN = {explicit.HEADER: "1"}
CREDS = {"X-DigitalOcean-Api-Token": "tok"}


def _result(response):
    if response.headers["content-type"].startswith("text/event-stream"):  # the transport answers as one SSE message
        data = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
        return json.loads(data[-1])["result"]
    return response.json()["result"]


@pytest.fixture
def rpc(monkeypatch):
    sent = []

    async def send(client, request, **kw):
        sent.append(request)
        return httpx.Response(200, json={"meta": {"total": 0}, "links": {}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    app = build_app(get_settings(), check_grant=explicit.opened)
    with TestClient(app) as client:

        def call(method, params=None, headers=None):
            r = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                headers={"Accept": "application/json, text/event-stream", **CREDS, **(headers or {})},
            )
            assert r.status_code == 200, r.text
            return _result(r)

        call.sent = sent
        yield call


def tools(result):
    return {t["name"]: t for t in result["tools"]}


def _served(cls):
    return [op["name"] for op in OPS if op["cls"] == cls]


def _args(op):
    vals = {"string": "v1", "integer": 7, "number": 1.5, "boolean": True}
    return {p["py"]: ([vals.get(p["item"], "v1")] if p["type"] == "array" else p["enum"][0] if p.get("enum") else vals.get(p["type"], "v1"))
            for p in op["params"] if p["req"]}


def test_listed_only_with_the_header(rpc):
    plain = tools(rpc("tools/list"))
    opened = tools(rpc("tools/list", headers=OPEN))
    original = {t.name for t in asyncio.run(build_fastmcp().list_tools())}
    assert set(plain) == original  # without the header: exactly the tools there were before
    new = set(opened) - set(plain)
    assert new == {op["name"] for op in OPS} and len(new) == 837  # all four classes, each behind the header
    assert all(opened[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: opened[n] for n in plain} == plain
    assert set(tools(rpc("tools/list"))) == set(plain)


def test_a_new_tool_is_refused_without_the_header(rpc):
    op = next(o for o in OPS if o["cls"] == "read")
    refused = rpc("tools/call", {"name": op["name"], "arguments": _args(op)})
    assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent  # nothing went to the vendor


def test_a_new_tool_runs_with_the_header(rpc):
    op = next(o for o in OPS if o["cls"] == "read")
    result = rpc("tools/call", {"name": op["name"], "arguments": _args(op)}, OPEN)
    assert not result.get("isError"), result
    assert len(rpc.sent) == 1


@pytest.mark.parametrize("cls", ["write", "high_risk", "restricted_read"])
def test_changes_and_restricted_reads_are_served_but_only_with_the_header(rpc, cls):
    names = _served(cls)
    assert names
    plain = tools(rpc("tools/list"))
    opened = tools(rpc("tools/list", headers=OPEN))
    assert not set(names) & set(plain)
    assert set(names) <= set(opened)
    assert all(opened[n]["_meta"][explicit.MARK] is True for n in names)
    for name in names[:5]:  # without the header the tool answers like one that does not exist
        refused = rpc("tools/call", {"name": name, "arguments": {}})
        assert refused["isError"] and "Unknown tool" in refused["content"][0]["text"]
    assert not rpc.sent


def test_a_change_runs_with_the_header_and_has_no_confirm_parameter(rpc):
    op = next(o for o in OPS if o["cls"] == "write" and o["method"] == "POST")
    assert "confirm" not in tools(rpc("tools/list", headers=OPEN))[op["name"]]["inputSchema"].get("properties", {})
    args = _args(op)
    if op["body"] and op["body"]["req"]:
        args["body"] = {"k": "v"}
    result = rpc("tools/call", {"name": op["name"], "arguments": args}, OPEN)
    assert not result.get("isError"), result
    assert len(rpc.sent) == 1


def test_a_secret_tool_is_listed_only_with_the_header_and_leads_with_its_warning(rpc):
    from digitalocean_mcp.tools.generated_notes import SECRET_TOOLS

    opened = tools(rpc("tools/list", headers=OPEN))
    plain = tools(rpc("tools/list"))
    for name in SECRET_TOOLS:
        assert name in opened and name not in plain
        assert opened[name]["description"].startswith("Returns a password / secret in plain text.")


def test_production_entry_passes_the_gate(monkeypatch):
    seen = {}

    def fake(settings=None, check_grant=None):
        seen["check_grant"] = check_grant
        return object()

    monkeypatch.setattr(entry, "build_app", fake)
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    entry.main()
    assert seen["check_grant"] is explicit.opened
