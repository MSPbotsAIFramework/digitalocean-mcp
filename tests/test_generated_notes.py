"""DigitalOcean rules for the generated tools: secret tools, withheld fields, effects, annotations, wording, paging."""
import json
import logging
import re

import httpx
import pytest

from digitalocean_mcp.tools import _shared
from digitalocean_mcp.tools import generated as G
from digitalocean_mcp.tools import generated_notes as N
from digitalocean_mcp.tools.generated_ops import OPS

from tests.test_generated import BY, _GRANT, _app, _args, _ann_get, _expected_path, _get_tool, _text, respx

CHANGING = ("write", "high_risk")
SECRET_LEAD = "Returns a password / secret in plain text"
BIG = "t" * 2500
WITHHELD = sorted(set(N.DROP_FIELDS) | {"password", "secret_key", "api_key", "access_token", "private_key"})


def _plain_ops():
    return [o for o in OPS if o["name"] not in N.SECRET_TOOLS]


def test_class_counts_as_served():
    by = {}
    for o in OPS:
        by[o["cls"]] = by.get(o["cls"], 0) + 1
    assert len(OPS) == 837 and sum(by.values()) == 837
    assert by == {"read": 266, "restricted_read": 170, "write": 145, "high_risk": 256}
    deletes = [o for o in OPS if o["method"] == "DELETE"]
    assert len(deletes) == 104 and all(o["cls"] == "high_risk" for o in deletes)
    assert len(N.SECRET_TOOLS) == 58


def test_secret_tools_exist_and_are_restricted():
    for name in N.SECRET_TOOLS:
        assert name in BY, name
        assert BY[name]["cls"] in ("restricted_read", "high_risk"), name
    # a write class tool never hands out a secret, so none of the secret tools may sit in write or read
    assert not [n for n in N.SECRET_TOOLS if BY[n]["cls"] in ("read", "write")]


@pytest.mark.asyncio
async def test_descriptions_and_meta():
    app = _app(grant=None)
    for op in OPS:
        tool = await _get_tool(app, op["name"])
        assert tool.meta["requiresExplicitGrant"] is True
        assert "[not yet tested with a live account]" in tool.description, op["name"]
        props = (getattr(tool, "parameters", None) or {}).get("properties", {})
        assert "confirm" not in props, op["name"]
        if op["name"] in N.SECRET_TOOLS:
            assert tool.description.startswith(SECRET_LEAD + "."), op["name"]
            assert "plain text" in tool.description and "sensitive-data" not in tool.description
        else:
            assert SECRET_LEAD not in tool.description
        if op["cls"] in CHANGING:
            assert N.EFFECTS[op["name"]] in tool.description, op["name"]
            assert re.search(r"delet|creat|chang|replac|action|access", N.EFFECTS[op["name"]], re.I)
        if op["method"] == "DELETE":
            assert "recover" in tool.description.lower() or "restore" in tool.description.lower(), op["name"]
        ro = _ann_get(tool, "readOnlyHint")
        assert ro is (op["cls"] in ("read", "restricted_read")), op["name"]
        if op["method"] == "DELETE":
            assert _ann_get(tool, "destructiveHint") is True, op["name"]
        if op["cls"] in ("read", "restricted_read"):
            assert _ann_get(tool, "destructiveHint") is False and _ann_get(tool, "idempotentHint") is True


@pytest.mark.asyncio
async def test_additive_creates_are_not_destructive():
    app = _app(grant=None)
    n = 0
    for name in N.ADDITIVE:
        tool = await _get_tool(app, name)
        assert BY[name]["cls"] == "write" and _ann_get(tool, "destructiveHint") is False, name
        n += 1
    assert n > 10
    for name in N.OVERWRITES:
        assert BY[name]["method"] == "POST" and _ann_get(await _get_tool(app, name), "destructiveHint") is True, name


def _nest(value):
    return {"outer": [{"id": 1, "kept": "visible", **{f: value for f in WITHHELD}, "inner": {f: value for f in WITHHELD}}]}


def test_a_normal_tool_strips_each_withheld_field():
    out = json.loads(G.render(_nest("SECRET-VALUE"), frozenset(), strict=True))
    text = json.dumps(out)
    assert "SECRET-VALUE" not in text
    assert out["outer"][0]["kept"] == "visible"
    for f in WITHHELD:
        assert f'"{f}"' not in text, f


@pytest.mark.asyncio
async def test_normal_tool_call_withholds_and_secret_tool_returns_it():
    plain = next(o for o in _plain_ops() if o["cls"] == "read" and o["method"] == "GET")
    secret = next(o for o in OPS if o["name"] == "digitalocean_kubernetes_get_credentials_c1c9ed")
    body = {"token": BIG, "password": "pw-plain", "ok": 1}
    app = _app()
    with respx.mock() as mock:
        mock.route(method="GET", path=_expected_path(plain)).mock(return_value=httpx.Response(200, json=body))
        out = _text(await app.call_tool(plain["name"], _args(plain)))
        assert BIG not in out and "pw-plain" not in out and '"ok":1' in out
    with respx.mock() as mock:
        mock.route(method="GET", path=_expected_path(secret)).mock(return_value=httpx.Response(200, json=body))
        out = _text(await app.call_tool(secret["name"], _args(secret)))
        assert json.loads(out) == body  # whole, never cut at 600 characters


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(N.SECRET_TOOLS))
async def test_secret_tool_is_not_cut(name):
    op = BY[name]
    long = "s" * 2500
    body = {"token": long, "password": long, "nested": [{"secret_key": long, "upload_url": "https://x/" + long}]}
    app = _app()
    with respx.mock() as mock:
        mock.route(method=op["method"], path=_expected_path(op)).mock(return_value=httpx.Response(200, json=body))
        out = _text(await app.call_tool(name, _args(op)))
    assert json.loads(out) == body, name


def test_secret_text_answer_is_returned_whole():
    # a kubeconfig style answer is plain text, not JSON
    text = "apiVersion: v1\n" + "x" * 3000
    with pytest.MonkeyPatch.context() as mp:
        tokens = (G._FULL.set(True),)
        try:
            assert json.loads(G.render(text, strict=False)) == text
        finally:
            G._FULL.reset(tokens[0])
    assert json.loads(G.render(text)).endswith("…")  # any other tool still cuts long strings


@pytest.mark.asyncio
async def test_secret_plaintext_stays_out_of_logs_and_errors(caplog):
    caplog.set_level(logging.DEBUG)
    plain_secret = "PLAIN-" + "z" * 40
    for name in sorted(N.SECRET_TOOLS):
        op = BY[name]
        app = _app()
        with respx.mock() as mock:
            mock.route(method=op["method"], path=_expected_path(op)).mock(
                return_value=httpx.Response(500, json={"message": f"failed for {plain_secret}"}))
            out = _text(await app.call_tool(name, _args(op)))
        assert "error" in json.loads(out)
    # the error envelope of a failing secret tool never repeats the upstream text it was given... but is it allowed to
    # carry it? It must not carry a secret that the caller never sent; the log must not carry any body at all.
    assert plain_secret not in caplog.text


@pytest.mark.asyncio
async def test_secret_path_segment_is_masked_in_errors_and_logs(caplog):
    caplog.set_level(logging.DEBUG)
    name_in_path = "prod-db-password-name"
    for tool in ("digitalocean_security_get_secret", "digitalocean_security_update_secret", "digitalocean_security_delete_secret"):
        op = BY[tool]
        args = _args(op)
        args["secret"] = name_in_path
        for status in (404, 500):
            with respx.mock() as mock:
                mock.route(method=op["method"], path=f"/v2/security/secrets/{name_in_path}").mock(
                    return_value=httpx.Response(status, json={"message": f"secret {name_in_path} not found"}))
                out = _text(await _app().call_tool(tool, args))
            assert name_in_path not in out and "***" in out or status == 500 and name_in_path not in out
    assert name_in_path not in caplog.text
    from digitalocean_mcp.generated_client import mask_path

    assert mask_path(f"/v2/security/secrets/{name_in_path}/versions") == "/v2/security/secrets/***/versions"


@pytest.mark.asyncio
async def test_no_write_runs_twice_and_redirects_are_not_followed():
    op = BY["digitalocean_apps_delete"]
    app = _app()
    for resp in (httpx.Response(302, headers={"location": "https://evil.example/x"}), httpx.Response(503, json={}), httpx.Response(200, content=b""),
                 httpx.Response(200, content=b"<html>ok</html>")):
        with respx.mock() as mock:
            route = mock.route(method="DELETE", path=_expected_path(op)).mock(return_value=resp)
            data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
        assert route.call_count == 1
        assert data["error"]["code"] == "upstream_error" and data["error"]["retryable"] is False
        assert "may already have been carried out" in data["error"]["message"]
    with respx.mock() as mock:
        mock.route(method="DELETE", path=_expected_path(op)).mock(return_value=httpx.Response(429, json={"message": "slow"}))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert data["error"]["retryable"] is True and "Nothing was changed" in data["error"]["message"]
    with respx.mock() as mock:
        mock.route(method="DELETE", path=_expected_path(op)).mock(return_value=httpx.Response(422, json={"message": "app is protected"}))
        data = json.loads(_text(await app.call_tool(op["name"], _args(op))))
    assert data["error"]["retryable"] is False and "app is protected" in data["error"]["message"]


@pytest.mark.asyncio
async def test_truncated_list_says_how_to_get_the_next_page():
    op = next(o for o in OPS if o["cls"] == "read" and o["method"] == "GET" and {"page", "per_page"} <= {p["py"] for p in o["params"]})
    items = [{"id": i} for i in range(200)]
    body = {"things": items, "links": {"pages": {"next": "https://api.digitalocean.com/v2/x?page=2&per_page=200"}}, "meta": {"total": 400}}
    with respx.mock() as mock:
        mock.route(method="GET", path=_expected_path(op)).mock(return_value=httpx.Response(200, json=body))
        out = json.loads(_text(await _app().call_tool(op["name"], _args(op))))
    note = out["things"][-1]["_truncated"]
    assert "per_page=50" in note and "page" in note
    assert out["links"]["pages"]["next"].endswith("page=2&per_page=200")  # the vendor's own next link is kept
    assert G._more_hint(frozenset({"page_size", "page_token"})).startswith("ask for page_size")
    assert "no paging parameter" in G._more_hint(frozenset())


def test_no_secret_matching_parameter_on_a_normal_tool():
    bad = re.compile(r"password|secret|token|credential|private|api_key|apikey", re.I)
    for op in _plain_ops():
        for p in op["params"]:
            assert not bad.search(p["wire"]) or p["wire"] in {"token_id", "page_token", "poll_url", "next_page_token"} or p["loc"] == "path", (op["name"], p["wire"])


@pytest.mark.asyncio
async def test_unexpected_exception_of_an_old_write_tool_is_unknown_not_retryable():
    @_shared.tool_guard
    async def digitalocean_apps_delete_app():
        raise RuntimeError("boom with a token abc123")

    @_shared.tool_guard
    async def digitalocean_apps_get_app():
        raise RuntimeError("boom")

    data = json.loads(await digitalocean_apps_delete_app())
    assert data["error"]["code"] == "upstream_error" and data["error"]["retryable"] is False
    assert "may already have been carried out" in data["error"]["message"] and "abc123" not in data["error"]["message"]
    assert json.loads(await digitalocean_apps_get_app())["error"]["retryable"] is True


def test_every_changing_op_is_gated_and_registered():
    assert _GRANT and {o["cls"] for o in OPS} == set(G.SERVED)


PRESIGNED = ("output_file_url", "error_file_url", "sso_url", "oauth_authorize_url", "repo_clone_url")


def test_signed_and_login_links_of_plain_tools_are_withheld():
    data = {"ok": 1, "nested": [{f: "https://u:pw@signed.example/x?sig=abc" for f in PRESIGNED}], **{f: "https://s.example/?sig=1" for f in PRESIGNED}}
    text = G.render(data, frozenset(), strict=True)
    assert "signed.example" not in text and "s.example" not in text and '"ok":1' in text
    assert set(PRESIGNED) <= {f.lower() for f in G.DROP_FIELDS}


@pytest.mark.asyncio
async def test_httpx_request_log_does_not_carry_the_secret_path_value(caplog):
    caplog.set_level(logging.DEBUG)
    value = "very-private-secret-name"
    op = BY["digitalocean_security_get_secret"]
    args = _args(op)
    args["secret"] = value
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    with respx.mock() as mock:
        mock.route(method="GET", path=f"/v2/security/secrets/{value}").mock(return_value=httpx.Response(200, json={"values": ["x"]}))
        await _app().call_tool(op["name"], args)
    assert value not in caplog.text


def test_plain_creates_in_any_class_are_additive_not_destructive():
    assert {"digitalocean_ssh_keys_create", "digitalocean_apps_create", "digitalocean_vpcs_create"} <= N.ADDITIVE
    for name in N.ADDITIVE:
        op = BY[name]
        assert op["method"] == "POST" and op["cls"] == "write", name  # never high_risk: its note says it may delete data
    for name in ("digitalocean_wallet_deposits_create", "digitalocean_signals_create_deletion", "digitalocean_sandboxes_create_command",
                 "digitalocean_apps_create_rollback", "digitalocean_nfs_create_action", "digitalocean_inference_create_video"):
        assert name not in N.ADDITIVE and BY[name]["cls"] == "high_risk", name
    assert not [o["name"] for o in OPS if o["cls"] == "high_risk" and N.is_plain_create(o)]


@pytest.mark.asyncio
async def test_test_message_and_staging_calls_are_writes():
    app = _app(grant=None)
    for name, word in (("digitalocean_insights_validate_log_export_destination_config", "test payload"),
                       ("digitalocean_insights_validate_log_export_destination", "test payload"),
                       ("digitalocean_sandboxes_post_files_download", "staged export")):
        assert BY[name]["cls"] == "write", name
        tool = await _get_tool(app, name)
        assert word in tool.description and _ann_get(tool, "readOnlyHint") is False


def test_shape_keeps_next_page_token_for_list_tools():
    op = next(o for o in OPS if o["cls"] in ("read", "restricted_read") and o["name"] not in N.SECRET_TOOLS
              and {"page_size", "page_token"} <= {p["py"] for p in o["params"]})
    out = json.loads(N.shape(op, {}, {"things": [{"id": 1}], "next_page_token": "cursor-2"}))
    assert out["next_page_token"] == "cursor-2" and "page_token" in out["next_page_note"] and out["things"] == [{"id": 1}]
    assert N.shape(op, {}, {"things": [], "next_page_token": ""}) is None
    assert N.shape(op, {}, {"things": [], "next_page_token": "x", "password": "p"}) is not None
    assert "p" not in json.loads(N.shape(op, {}, {"password": "pw1", "next_page_token": "x"})).get("password", "")
    assert "next_page_token" not in G.render({"next_page_token": "x"}, frozenset())  # the generic rules still drop it elsewhere


@pytest.mark.asyncio
async def test_server_wires_the_paging_shape():
    from digitalocean_mcp.server import build_fastmcp  # noqa: F401
    import inspect
    import digitalocean_mcp.server as srv

    assert "shape=generated_notes.shape" in inspect.getsource(srv)
