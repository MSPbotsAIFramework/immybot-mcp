"""A change is sent to the vendor once, and an unclear outcome is reported as such ."""

import json

import httpx
import pytest

from immybot_mcp import api_client as api

WRITES = ["POST", "PUT", "PATCH", "DELETE"]
SENT = [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
NOT_SENT = [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]


@pytest.fixture
def upstream(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(api.asyncio, "sleep", no_sleep)
    seen = []

    def client(outcome):
        def handler(request):
            if "oauth2" in request.url.path:
                return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
            seen.append(request)
            if isinstance(outcome, int):
                return httpx.Response(outcome, json={"message": "vendor says no"}, headers={"Retry-After": "1"})
            raise outcome("boom", request=request)

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return api.ImmyBotClient(api.ImmyBotCredentials("sub", "tid", "cid", "sec"), http)

    client.seen = seen
    return client


async def failure(client, write):
    with pytest.raises(api.ImmyBotError) as caught:
        await client.request(write, "/api/v1/x", strict_write=write != "GET", json_body={"a": 1} if write != "GET" else None)
    return json.loads(caught.value.to_envelope())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [301, 302, 307, 308, 500, 502, 503, 504, 408, *SENT])
async def test_unclear_write_is_sent_once_and_says_so(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already have been carried out" in error["message"] and "do not run it again" in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [400, 403, 404, 409, 422, 429, *NOT_SENT])
async def test_refused_or_never_sent_is_not_called_unclear(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is (outcome == 429)  # a 429 was not carried out, so it may be sent again
    assert "may already" not in error["message"]
    if outcome == 429:
        assert "Not carried out" in error["message"] and "send it again" in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [429, 503, httpx.ReadTimeout])
async def test_reads_are_still_retried(upstream, outcome):
    error = await failure(upstream(outcome), "GET")
    assert len(upstream.seen) == api._MAX_RETRIES + 1
    assert error["retryable"] is True


@pytest.mark.asyncio
async def test_a_get_that_changes_state_is_sent_once(upstream):
    client = upstream(503)
    with pytest.raises(api.ImmyBotError) as caught:
        await client.request("GET", "/api/v1/maintenance-sessions/1/cancel", strict_write=True, side_effect=True)
    assert len(upstream.seen) == 1 and caught.value.retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,ok", [(httpx.Response(204), True), (httpx.Response(200, json={"id": 1}), True),
                                       (httpx.Response(200, text="<html>x</html>"), False), (httpx.Response(200, content=b""), False)])
async def test_only_a_clear_answer_confirms_a_change(answer, ok):
    def handler(request):
        if "oauth2" in request.url.path:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return answer

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = api.ImmyBotClient(api.ImmyBotCredentials("sub", "tid", "cid", "sec"), http)
    if ok is False:
        with pytest.raises(api.ImmyBotError) as caught:
            await client.request("POST", "/api/v1/x", strict_write=True)
        assert "may already have been carried out" in caught.value.message
    else:
        result = await client.request("POST", "/api/v1/x", strict_write=True)
        assert (result == {"no_content": True}) if answer.status_code == 204 else (result is None or result == {"id": 1})


@pytest.mark.asyncio
async def test_a_redirect_is_not_followed(upstream):
    client = upstream(307)
    with pytest.raises(api.ImmyBotError):
        await client.request("POST", "/api/v1/x", strict_write=True, json_body={})
    assert len(upstream.seen) == 1


def _old_client(response):
    seen = []

    def handler(request):
        if "oauth2" in request.url.path:
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        seen.append(request)
        if isinstance(response, type) and issubclass(response, Exception):
            raise response("boom", request=request)
        return response

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return api.ImmyBotClient(api.ImmyBotCredentials("sub", "tid", "cid", "sec"), http), seen


@pytest.mark.parametrize("method", ["post", "put"])
@pytest.mark.parametrize(
    "response",
    [httpx.Response(500, json={}), httpx.Response(302), httpx.Response(200, text="<ok>", headers={"content-type": "text/plain"}), httpx.ReadTimeout],
)
def test_hand_written_change_with_unclear_result_is_not_retryable(method, response):
    import asyncio

    client, seen = _old_client(response)
    with pytest.raises(api.ImmyBotError) as caught:
        asyncio.run(getattr(client, method)("computers/1/reinventory"))
    assert len(seen) == 1
    assert "may already have been carried out" in caught.value.message
    assert caught.value.retryable is False


def test_hand_written_change_429_is_sent_once_and_retryable():
    import asyncio

    client, seen = _old_client(httpx.Response(429, json={}))
    with pytest.raises(api.ImmyBotError) as caught:
        asyncio.run(client.post("computers/1/reinventory"))
    assert len(seen) == 1 and caught.value.retryable is True and "Not carried out" in caught.value.message


def test_plain_text_answer_of_a_spec_path_is_not_cut():
    import asyncio

    client, _ = _old_client(httpx.Response(200, text="A" * 50000, headers={"content-type": "text/plain"}))
    assert len(asyncio.run(client.request("GET", "/api/v1/x"))["output"]) == 50000


def test_secret_post_with_plain_text_answer_is_returned():
    import asyncio

    client, _ = _old_client(httpx.Response(200, text="tok-123", headers={"content-type": "text/plain"}))
    out = asyncio.run(client.request("POST", "/api/v1/personal-access-tokens", strict_write=True))
    assert out == {"output": "tok-123"}


_PLAIN_WRITES = [
    "/api/v1/provider-links/3/agents/install-on-computer/9",
    "/api/v1/provider-links/3/agents/7/refresh-device-online-status",
    "/api/v1/provider-links/3/agents/7/delete-offline-agent-from-computer",
    "/api/v1/provider-links/3/agents/sync",
]
_SECRET_POSTS = [
    "/api/v1/provider-links/3/agents/executable-uri",
    "/api/v1/provider-links/3/agents/executable-uri-with-onboarding",
    "/api/v1/provider-links/3/agents/provisioning-package-uri-with-onboarding",
    "/api/v1/provider-links/3/agents/powershell-install-script",
    "/api/v1/provider-links/3/agents/bash-install-script-with-onboarding",
    "/api/v1/installers/register",
    "/api/v1/personal-access-tokens",
]


@pytest.mark.parametrize("path", _PLAIN_WRITES)
@pytest.mark.parametrize("response", [httpx.Response(200, text="OK", headers={"content-type": "text/plain"}), httpx.Response(200, text="<html>x</html>", headers={"content-type": "text/html"})])
def test_provider_link_agent_writes_with_non_json_answer_are_unknown(path, response):
    import asyncio

    client, seen = _old_client(response)
    with pytest.raises(api.ImmyBotError) as caught:
        asyncio.run(client.request("POST", path, strict_write=True))
    assert len(seen) == 1 and "may already have been carried out" in caught.value.message and caught.value.retryable is False


@pytest.mark.parametrize("path", _SECRET_POSTS)
def test_secret_posts_return_plain_text_but_html_is_unknown(path):
    import asyncio

    client, _ = _old_client(httpx.Response(200, text="tok-123", headers={"content-type": "text/plain"}))
    assert asyncio.run(client.request("POST", path, strict_write=True)) == {"output": "tok-123"}
    client, _ = _old_client(httpx.Response(200, text="<!doctype html><p>", headers={"content-type": "text/html"}))
    with pytest.raises(api.ImmyBotError) as caught:
        asyncio.run(client.request("POST", path, strict_write=True))
    assert "may already have been carried out" in caught.value.message and caught.value.retryable is False


@pytest.mark.parametrize("status", [200, 201, 202])
@pytest.mark.parametrize("body", [b"", b"null"])
def test_hand_written_change_with_empty_answer_is_unknown(status, body):
    import asyncio

    client, seen = _old_client(httpx.Response(status, content=body))
    with pytest.raises(api.ImmyBotError) as caught:
        asyncio.run(client.post("computers/1/reinventory"))
    assert len(seen) == 1 and "may already have been carried out" in caught.value.message and caught.value.retryable is False


def test_hand_written_change_204_is_done():
    import asyncio

    client, _ = _old_client(httpx.Response(204))
    assert asyncio.run(client.post("computers/1/reinventory")) == {"no_content": True}
