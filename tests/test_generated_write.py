# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""Every changing tool sends once, reports an unclear outcome as such, and shows the vendor's reason for a refusal."""
import asyncio
import json

import httpx
import pytest
from mcp.server.fastmcp import FastMCP

from immybot_mcp import api_client as api
from immybot_mcp.tools import generated, generated_shape
from immybot_mcp.tools.generated_ops import OPS, EXCLUDED
OPS = [_o for _o in OPS if _o["name"] not in EXCLUDED]  # excluded ops are not registered

CHANGING = [o for o in OPS if o["cls"] in ("write", "high_risk")]
ALL = ("read", "restricted_read", "write", "high_risk")


def _val(p):
    if p["type"] == "array":
        return [p["enum"][0]] if p.get("enum") else ["a"]
    if p.get("enum"):
        return p["enum"][0]
    return {"string": "v1", "integer": 7, "number": 1.5, "boolean": True, "object": {"k": "v"}}[p["type"]]


def _args(op):
    a = {p["py"]: _val(p) for p in op["params"] if p["req"]}
    if op["body"] and op["body"]["req"]:
        a["body"] = {"file": "YQ=="} if op["body"]["kind"] == "multipart" else {"k": "v"}
    return a


_CLIENT = {}
_APP = FastMCP("t")
generated.register(_APP, lambda: _CLIENT["c"], check_grant=lambda n: True, guard=generated_shape.guard, shape=generated_shape.shape, served=ALL)


def _run(op, respond):
    seen = []

    def handler(request):
        if "oauth2" in request.url.path:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        seen.append(request)
        out = respond(request)
        if isinstance(out, Exception):
            raise out
        return out

    client = api.ImmyBotClient(api.ImmyBotCredentials("sub", "tid", "cid", "sec"), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    _CLIENT["c"] = client

    async def go():
        res = await _APP.call_tool(op["name"], _args(op))
        content = res[0] if isinstance(res, tuple) else res
        return "".join(c.text for c in content)

    return json.loads(asyncio.run(go())), seen


@pytest.mark.parametrize("op", CHANGING, ids=lambda o: o["name"])
@pytest.mark.parametrize("answer", [301, 307, 308, 500, 502, 503, 504, 408])
def test_unclear_outcome_is_sent_once_and_not_retryable(op, answer):
    out, seen = _run(op, lambda r: httpx.Response(answer, json={"message": "x"}, headers={"location": "https://x/y"} if answer < 400 else {}))
    assert len(seen) == 1
    assert out["error"]["retryable"] is False
    assert "may already have been carried out" in out["error"]["message"] and "Check in" in out["error"]["message"]


@pytest.mark.parametrize("op", CHANGING[::7], ids=lambda o: o["name"])
@pytest.mark.parametrize("error", [httpx.ReadTimeout("t"), httpx.RemoteProtocolError("p"), httpx.ReadError("r")])
def test_timeout_or_disconnect_is_unclear(op, error):
    out, seen = _run(op, lambda r: error)
    assert len(seen) == 1 and out["error"]["retryable"] is False and "may already have been carried out" in out["error"]["message"]


@pytest.mark.parametrize("op", CHANGING, ids=lambda o: o["name"])
def test_429_was_not_carried_out_and_may_be_sent_again(op):
    out, seen = _run(op, lambda r: httpx.Response(429, json={"message": "slow"}, headers={"Retry-After": "1"}))
    assert len(seen) == 1 and out["error"]["retryable"] is True
    assert "Not carried out" in out["error"]["message"]


@pytest.mark.parametrize("op", CHANGING, ids=lambda o: o["name"])
def test_a_refusal_shows_the_vendor_reason(op):
    out, seen = _run(op, lambda r: httpx.Response(422, json={"message": "Name is required", "errors": {"Name": ["too short"]}}))
    assert len(seen) == 1 and out["error"]["retryable"] is False
    assert "Name is required" in out["error"]["message"] and "may already" not in out["error"]["message"]


@pytest.mark.parametrize("op", CHANGING, ids=lambda o: o["name"])
def test_empty_200_is_not_a_confirmation_but_204_and_json_are(op):
    out, _ = _run(op, lambda r: httpx.Response(200, content=b""))
    assert "may already have been carried out" in out["error"]["message"]
    out, _ = _run(op, lambda r: httpx.Response(204))
    assert "error" not in out
    out, _ = _run(op, lambda r: httpx.Response(200, text="<html>shell</html>"))
    assert out["error"]["retryable"] is False
    out, _ = _run(op, lambda r: httpx.Response(200, json={"id": 5}))
    assert out == {"id": 5}


def test_a_get_that_acts_is_marked_and_sent_once():
    acting = [o for o in OPS if o["method"] == "GET" and o["cls"] == "high_risk"]
    assert len(acting) == 8
    for op in acting:
        out, seen = _run(op, lambda r: httpx.Response(503))
        assert len(seen) == 1 and out["error"]["retryable"] is False and "may already" in out["error"]["message"]


def test_descriptions_state_the_effect_and_not_tested():
    tools = {t.name: t for t in _APP._tool_manager.list_tools()}
    for op in CHANGING:
        d = tools[op["name"]].description
        assert "[not yet tested with a live account]" in d and (op["name"] in generated_shape.SECRET_TOOLS or "changes data" in d or "irreversibly change data" in d or "cannot be recalled" in d) and "confirm=true" not in d
    assert "restore" in tools["immybot_v1_computers_delete_computers"].description
