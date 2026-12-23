# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""What the review of the generated tools decided: counts, withheld fields, filters that could reveal them, paging, files."""
import asyncio
import json

import httpx
import pytest
from mcp.server.fastmcp import FastMCP

from immybot_mcp import api_client as api
from immybot_mcp.tools import explicit, generated, generated_shape
from immybot_mcp.tools.generated_ops import EFFECTS, OPS, EXCLUDED
OPS = [_o for _o in OPS if _o["name"] not in EXCLUDED]  # excluded ops are not registered

BY = {o["name"]: o for o in OPS}
READS = [op for op in OPS if op["cls"] == "read"]
ALL = ("read", "restricted_read", "write", "high_risk")


def test_counts_by_class():
    counts = {c: sum(1 for o in OPS if o["cls"] == c) for c in ALL}
    assert counts == {"read": 173, "restricted_read": 109, "write": 168, "high_risk": 125}
    assert sum(1 for o in OPS if o["method"] == "DELETE") == 41
    assert len({o["name"] for o in OPS}) == len(OPS)
    assert generated.SERVED == ("read", "restricted_read", "write", "high_risk")


def test_every_changing_tool_says_what_it_changes():
    changing = [o for o in OPS if o["cls"] in ("write", "high_risk")]
    assert {n for n in EFFECTS if BY.get(n, {}).get("cls") in ("write", "high_risk")} - set(EXCLUDED) == {o["name"] for o in changing}
    assert all(len(EFFECTS[o["name"]]) > 40 for o in changing)


def test_dropped_keys_never_leave_at_any_depth():
    for key in sorted(generated.DROP_FIELDS):
        for name in (key, key.upper()):
            out = generated.render({"rows": [{"id": 1, name: "SECRET", "in": {name: {"x": "SECRET"}}}], name: "SECRET"})
            assert json.loads(out) == {"rows": [{"id": 1}]}


def test_secret_looking_name_value_pairs_are_dropped():
    out = generated.render({"items": [{"name": "Local Admin Password", "value": "SECRET"}, {"name": "Colour", "value": "blue"}]})
    assert "SECRET" not in out and "blue" in out


def test_untested_tools_say_so():
    mcp = FastMCP("t")
    generated.register(mcp, lambda: None, check_grant=explicit.opened, served=ALL)
    tools = mcp._tool_manager.list_tools()
    assert len(tools) == len(OPS)
    assert generated.UNTESTED is True
    assert all("[not yet tested with a live account]" in t.description for t in tools)
    assert all(t.meta["requiresExplicitGrant"] is True for t in tools)


def test_every_class_is_registered_by_default_and_gated():
    mcp = FastMCP("t")
    generated.register(mcp, lambda: None, check_grant=explicit.opened)
    assert {t.name for t in mcp._tool_manager.list_tools()} == {o["name"] for o in OPS}


def test_nothing_is_registered_without_a_grant_check():
    mcp = FastMCP("t")
    generated.register(mcp, lambda: None)
    assert not mcp._tool_manager.list_tools()


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["filter", "sort", "select", "group", "filters", "sorts"])
@pytest.mark.parametrize("text", ["licenseValue", "[\"password\",\"=\",\"x\"]", "customAppRegSecret", "local_admin_password", "accessToken"])
async def test_a_filter_cannot_name_a_withheld_field(field, text):
    op = next(o for o in OPS if o["cls"] == "read" and any(p["py"] == field for p in o["params"]))
    out = await generated_shape.guard(op, {field: text}, None)
    assert out is not None and "invalid_argument" in out


@pytest.mark.asyncio
async def test_ordinary_filters_pass():
    op = next(o for o in OPS if o["cls"] == "read" and any(p["py"] == "filter" for p in o["params"]))
    assert await generated_shape.guard(op, {"filter": '["name","contains","a"]', "sort": "name"}, None) is None


def _paged(rows_out, kw):
    op = next(o for o in OPS if o["cls"] == "read" and {"take", "skip"} <= {p["py"] for p in o["params"]})
    return json.loads(generated_shape.shape(op, kw, rows_out) or "{}")


def test_next_page_is_named():
    out = _paged({"data": [{"id": i} for i in range(10)], "totalCount": 40}, {"take": 10, "skip": 20})
    assert "skip=30" in out["paging"]
    assert "paging" not in _paged({"data": [{"id": 1}], "totalCount": 1}, {"take": 10, "skip": 0})


def test_a_cut_page_says_how_to_get_the_rest():
    out = _paged({"data": [{"id": i, "v": "x" * 600} for i in range(100)], "totalCount": 100}, {"take": 100, "skip": 0})
    assert "smaller take" in out["paging"]


def _client(handler):
    def route(request):
        if "oauth2" in request.url.path:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return handler(request)

    return api.ImmyBotClient(api.ImmyBotCredentials("sub", "tid", "cid", "sec"), httpx.AsyncClient(transport=httpx.MockTransport(route)))


def _call(op_name, args, handler):
    mcp = FastMCP("t")
    generated.register(mcp, lambda: _client(handler), check_grant=lambda n: True, guard=generated_shape.guard,
                       shape=generated_shape.shape, served=ALL)

    async def run():
        res = await mcp.call_tool(op_name, args)
        content = res[0] if isinstance(res, tuple) else res
        return "".join(c.text for c in content)

    return asyncio.run(run())


def test_a_large_file_is_returned_as_size_and_hash_only():
    out = json.loads(_call("immybot_v1_computers_export_computers", {}, lambda r: httpx.Response(200, content=b"x" * 50000)))
    assert out["size_bytes"] == 50000 and len(out["sha256"]) == 64 and "content_base64" not in out and "larger than" in out["content_omitted"]


def test_upload_sends_one_chunk_as_multipart_once():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(204)

    body = {"file": "aGVsbG8=", "chunkMetadata": {"FileGuid": "g", "FileName": "a.bin", "Index": 0, "TotalCount": 2}}
    out = json.loads(_call("immybot_v1_software_upload_local_software_version_file", {"body": body}, handler))
    assert out == {"no_content": True} or out == {"ok": True} or "no_content" in out
    assert len(seen) == 1 and seen[0].url.path.startswith("/api/v1/software/")
    assert b"hello" in seen[0].content and b"FileGuid" in seen[0].content


def test_upload_with_bad_base64_sends_nothing():
    seen = []
    out = json.loads(_call("immybot_v1_software_upload_local_software_version_file", {"body": {"file": "***"}},
                           lambda r: seen.append(r) or httpx.Response(204)))
    assert out["error"]["code"] == "invalid_argument" and not seen


def test_a_plugin_catch_all_path_keeps_its_slashes():
    seen = []
    _call("immybot_v1_provider_links_provider_custom_route_get", {"provider_link_id": 3, "catch_all": "a/b"},
          lambda r: seen.append(r) or httpx.Response(200, json={}))
    assert seen[0].url.path == "/plugins/api/v1/3/a/b"


SECRET = sorted(generated_shape.SECRET_TOOLS)


def test_secret_tools_say_so_first_and_are_restricted_or_high_risk():
    mcp = FastMCP("t")
    generated.register(mcp, lambda: None, check_grant=explicit.opened)
    TOOLS = {t.name: t for t in mcp._tool_manager.list_tools()}
    assert len(SECRET) == 24
    for name in SECRET:
        assert TOOLS[name].description.startswith("Returns a password / secret in plain text.")
        assert BY[name]["cls"] in ("restricted_read", "high_risk")
    assert not [o["name"] for o in OPS if o["name"] not in SECRET and "plain text" in o["summary"]]


def test_secret_shows_only_in_its_own_tool():
    body = {"id": 1, "licenseValue": "LIC-SECRET", "plaintext": "PAT-SECRET"}
    mine = _call("immybot_v1_licenses_get", {"license_id": "1"}, lambda r: httpx.Response(200, json=body))
    assert "LIC-SECRET" in mine
    other = next(o for o in OPS if o["name"] not in SECRET and o["method"] == "GET" and o["cls"] == "restricted_read"
                 and not any(p["req"] for p in o["params"]))
    assert "LIC-SECRET" not in _call(other["name"], {}, lambda r: httpx.Response(200, json=body))


def test_a_secret_tool_error_does_not_echo_the_secret():
    out = _call("immybot_v1_licenses_get", {"license_id": "1"}, lambda r: httpx.Response(500, json={"licenseValue": "LIC-SECRET"}))
    assert "LIC-SECRET" not in out


def test_a_plain_string_url_is_returned_whole_by_its_tool():
    url = "https://store.example/blob?sig=" + "a" * 900
    out = _call("immybot_v1_media_get_local_download_url", {"id": "1"}, lambda r: httpx.Response(200, json=url))
    assert url in out


def test_secret_tool_descriptions_do_not_claim_secrets_are_withheld():
    mcp = FastMCP("t")
    generated.register(mcp, lambda: None, check_grant=explicit.opened)
    by = {t.name: t for t in mcp._tool_manager.list_tools()}
    for name in SECRET:
        assert "secrets are withheld" not in by[name].description and "plain text" in by[name].description


@pytest.mark.parametrize("name", ["immybot_v1_configurable_installers_register_device", "immybot_v1_configurable_installers_rekey_device"])
def test_device_keys_are_secret_tools_only(name):
    assert name in SECRET
    assert "PRIM" not in generated.render({"primaryKey": "PRIM", "secondaryKey": "SEC", "ok": 1})


def test_parameter_values_and_token_pairs_are_withheld():
    out = generated.render({"taskParameterValues": {"InstallToken": {"value": "TOKVAL"}}, "x": [{"name": "API Token", "value": "PAIRTOK"}]})
    assert "TOKVAL" not in out and "PAIRTOK" not in out


def test_a_parsed_filter_reaches_the_vendor_as_json_text():
    seen = {}

    def h(r):
        seen.update(dict(r.url.params))
        return httpx.Response(200, json={"data": [], "totalCount": 0})

    _call("immybot_v1_computers_dx_get", {"filter": ["name", "contains", "x"]}, h)
    assert json.loads(seen["filter"]) == ["name", "contains", "x"]


def test_a_small_file_is_returned_whole():
    raw = b"a,b\n" * 1000
    out = json.loads(_call("immybot_v1_computers_export_computers", {}, lambda r: httpx.Response(200, content=raw, headers={"content-type": "text/csv"})))
    import base64
    assert base64.b64decode(out["content_base64"]) == raw


def test_a_redirect_on_a_read_is_an_error():
    out = _call("immybot_v1_tags_get_all", {}, lambda r: httpx.Response(302, headers={"location": "https://x/"}))
    assert "redirect" in out and "empty" not in out


def test_actions_that_delete_or_overwrite_are_destructive():
    mcp = FastMCP("t")
    generated.register(mcp, lambda: None, check_grant=explicit.opened)
    by = {t.name: t for t in mcp._tool_manager.list_tools()}
    assert by["immybot_v1_computers_update_notes"].annotations.destructiveHint is True
    assert by["immybot_v1_tenants_remove_parent_tenant"].annotations.destructiveHint is True


def test_every_path_parameter_is_in_the_path():
    import re
    for op in OPS:
        wires = {p["wire"] for p in op["params"] if p["loc"] == "path"}
        assert wires == set(re.findall(r"\{(\w+)\}", op["path"])), op["name"]


def test_secret_tools_return_long_strings_whole():
    name = next(iter(generated_shape.SECRET_TOOLS))
    op = BY[name]
    long = "A" * 50000
    out = generated_shape.shape(op, {}, {"url": long})
    assert long in out
