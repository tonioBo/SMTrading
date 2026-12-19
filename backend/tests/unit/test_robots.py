"""The shared robots.txt rule (uso 5 «fonti europee» and uso 6 «documenti societari»): a page is read only when the
site's robots.txt lets our User-Agent read it. No robots.txt (404): allowed. Unreadable (an HTTP error, a status
≥ 400 other than 404, a failed request): not allowed. robots.txt is asked once per site and cache."""

import asyncio

import httpx
import pytest

from smtrading.common import robots

UA = "SMTrading-prova/1.0"


class Fake:
    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        got = self.routes.get(str(req.url))
        if isinstance(got, Exception):
            raise got
        if got is None:
            return httpx.Response(404, text="nf")
        status, body = got
        return httpx.Response(status, text=body)

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


async def test_allowed_disallowed_and_asked_once_per_site_with_our_user_agent():
    fake = Fake({"https://a.example/robots.txt": (200, "User-agent: *\nDisallow: /private/\n")})
    cache: dict = {}
    async with fake.client() as http:
        assert await robots.consentito(http, "https://a.example/rss.xml", cache, user_agent=UA)
        assert not await robots.consentito(http, "https://a.example/private/rss.xml", cache, user_agent=UA)
    assert [str(r.url) for r in fake.requests] == ["https://a.example/robots.txt"]
    assert fake.requests[0].headers["User-Agent"] == UA


async def test_rules_for_our_user_agent_by_name():
    fake = Fake({"https://a.example/robots.txt": (200, ("User-agent: SMTrading-prova\nDisallow: /\n\n"
                                                       "User-agent: *\nAllow: /\n"))})
    async with fake.client() as http:
        assert not await robots.consentito(http, "https://a.example/rss.xml", {}, user_agent=UA)
        assert await robots.consentito(http, "https://a.example/rss.xml", {}, user_agent="Altro/1.0")


async def test_no_robots_is_allowed_unreadable_is_not():
    fake = Fake({"https://b.example/robots.txt": (503, "down"),
                 "https://c.example/robots.txt": httpx.ConnectError("refused")})
    async with fake.client() as http:
        cache: dict = {}
        assert await robots.consentito(http, "https://a.example/rss.xml", cache, user_agent=UA)  # 404
        assert await robots.regole(http, "https://a.example/x", cache, user_agent=UA) is not None
        assert not await robots.consentito(http, "https://b.example/rss.xml", cache, user_agent=UA)
        assert await robots.regole(http, "https://b.example/x", cache, user_agent=UA) is None
        assert not await robots.consentito(http, "https://c.example/rss.xml", cache, user_agent=UA)
        assert not await robots.consentito(http, "ftp://a.example/rss.xml", cache, user_agent=UA)
    assert len(fake.requests) == 3  # one per site


async def test_a_redirect_never_reaches_the_home_network_and_the_reason_is_told():
    seen = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        to = {"a.example": "http://192.168.1.5/admin", "b.example": "https://www.b.example/robots.txt",
              "e.example": "https://host.docker.internal./robots.txt"}.get(req.url.host)
        if to:
            return httpx.Response(301, headers={"location": to})
        if req.url.host == "c.example":
            raise httpx.ConnectError("x")
        if req.url.host == "d.example":
            return httpx.Response(503)
        return httpx.Response(200, text="User-agent: *\nDisallow: /no/\n")

    errori: dict[str, str] = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(h), follow_redirects=True) as http:
        async def regole(host):
            return await robots.regole(http, f"https://{host}/x", {}, user_agent=UA, errori=errori)

        assert await regole("a.example") is None and await regole("e.example") is None
        rp = await regole("b.example")
        assert rp is not None and not rp.can_fetch(UA, "https://b.example/no/1")
        assert await regole("c.example") is None and await regole("d.example") is None
    assert not any("192.168" in u or "docker" in u for u in seen)
    assert errori == {"https://c.example": "connessione", "https://d.example": "server"}


async def test_a_huge_robots_is_unreadable(monkeypatch):
    monkeypatch.setattr(robots, "MAX_BYTES", 100)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text="#" * 101))
    async with httpx.AsyncClient(transport=transport) as http:
        assert await robots.regole(http, "https://a.example/x", {}, user_agent=UA) is None


async def test_an_interrupted_read_is_a_network_failure_for_the_site():
    """The caller's time limit stops the read: the site's next feed learns it was the network, not the source."""
    async def lento(request):
        await asyncio.sleep(30)

    cache, errori = {}, {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lento)) as http:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await robots.regole(http, "https://lento.example/a", cache, user_agent="x", errori=errori)
        assert await robots.regole(http, "https://lento.example/b", cache, user_agent="x", errori=errori) is None
    assert errori == {"https://lento.example": "connessione"}
