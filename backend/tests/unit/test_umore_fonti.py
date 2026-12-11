"""The social sources (uso 9): Bluesky (createSession with the app password, then searchPosts) and Reddit (OAuth
client_credentials, then the subreddits' search), on a fake transport: what they read, what they skip (moderation
labels, NSFW, pinned, removed), a generic User-Agent, credentials never in an error, nothing read without them."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from smtrading.datasources.base import DATA_SOURCES, NotConfigured, SourceError
from smtrading.umore import fonti


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def bsky_post(uri, text, labels=()):
    return {"uri": uri, "record": {"text": text, "createdAt": "2026-12-11T10:00:00.000Z"}, "labels": list(labels),
            "author": {"handle": "someone.bsky.social", "did": "did:plc:x"}}


def test_registered_and_born_off_in_the_seed():
    from smtrading.connectors.service import DATA_SOURCES_BORN_OFF, DEFAULT_ENABLED

    for n in ("social_bluesky", "social_reddit"):
        assert n in DATA_SOURCES and n in DATA_SOURCES_BORN_OFF and n not in DEFAULT_ENABLED


async def test_bluesky_login_then_search_skips_labelled():
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.path.endswith("createSession"):
            assert json.loads(req.content) == {"identifier": "acct.bsky.social", "password": "app-pw"}
            return httpx.Response(200, json={"accessJwt": "tok", "did": "did:plc:me"})
        assert req.headers["authorization"] == "Bearer tok"
        assert req.url.params["q"] == "$TSLA" and req.url.params["sort"] == "latest"
        return httpx.Response(200, json={"posts": [bsky_post("at://a/1", "$TSLA up"),
                                                   bsky_post("at://a/2", "spam", labels=[{"val": "spam"}]),
                                                   bsky_post("at://a/3", "  ")]})

    async with client(handler) as http:
        src = fonti.Bluesky({"handle": "acct.bsky.social", "app_password": "app-pw"}, http)
        posts = await src.cerca("$TSLA")
        await src.cerca("$TSLA")  # the session is reused
    assert posts == [fonti.Post("at://a/1", "$TSLA up", datetime(2026, 12, 11, 10, 0, tzinfo=UTC))]
    assert sum(r.url.path.endswith("createSession") for r in seen) == 1
    assert all(r.headers["user-agent"] == fonti.USER_AGENT for r in seen)
    assert src.outcome == (True, None)


async def test_bluesky_without_credentials_reads_nothing():
    async with client(lambda r: pytest.fail("no request without credentials")) as http:
        with pytest.raises(NotConfigured):
            await fonti.Bluesky({}, http).cerca("$TSLA")


async def test_bluesky_rejected_credentials_never_in_message():
    async with client(lambda r: httpx.Response(401, json={"error": "AuthenticationRequired"})) as http:
        src = fonti.Bluesky({"handle": "acct", "app_password": "secret-pw"}, http)
        with pytest.raises(SourceError) as e:
            await src.cerca("$TSLA")
    assert "credenziali rifiutate" in str(e.value) and "secret-pw" not in str(e.value) and "http" not in str(e.value)
    assert src.outcome == (False, "HTTP 401")


async def test_reddit_client_credentials_then_search_skips_nsfw_pinned_removed():
    seen: list[httpx.Request] = []

    def child(name, title, **kw):
        return {"kind": "t3", "data": {"name": name, "title": title, "selftext": "body", "created_utc": 1765447200,
                                       "author": "someone", **kw}}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.url.host == "www.reddit.com":
            assert req.headers["authorization"].startswith("Basic ")
            assert b"grant_type=client_credentials" in req.content
            return httpx.Response(200, json={"access_token": "tok", "token_type": "bearer"})
        assert req.url.host == "oauth.reddit.com" and req.headers["authorization"] == "Bearer tok"
        assert req.url.path == f"/r/{fonti.REDDIT_SUBREDDITS}/search"
        assert req.url.params["restrict_sr"] == "1" and req.url.params["q"] == "$ENI"
        return httpx.Response(200, json={"data": {"children": [
            child("t3_a", "Eni results"), child("t3_b", "x", over_18=True), child("t3_c", "x", stickied=True),
            child("t3_d", "x", removed_by_category="moderator")]}})

    async with client(handler) as http:
        posts = await fonti.Reddit({"client_id": "id", "client_secret": "sec"}, http).cerca("$ENI")
    assert [(p.id, p.testo) for p in posts] == [("t3_a", "Eni results body")]
    assert posts[0].postato_at == datetime.fromtimestamp(1765447200, UTC)
    assert all(r.headers["user-agent"] == fonti.USER_AGENT for r in seen)


async def test_reddit_user_agent_and_subreddits_from_config():
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["user-agent"] == "server:x:v1"
        if req.url.host == "www.reddit.com":
            return httpx.Response(200, json={"access_token": "tok"})
        assert req.url.path == "/r/stocks/search"
        return httpx.Response(200, json={"data": {"children": []}})

    async with client(handler) as http:
        src = fonti.Reddit({"client_id": "i", "client_secret": "s", "user_agent": "server:x:v1",
                            "subreddits": "stocks"}, http)
        assert await src.cerca("$TSLA") == []


async def test_unreadable_answer_is_a_source_error():
    async with client(lambda r: httpx.Response(200, content=b"<html>")) as http:
        with pytest.raises(SourceError):
            await fonti.Reddit({"client_id": "i", "client_secret": "s"}, http).cerca("$TSLA")
