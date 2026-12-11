"""The shared robots.txt rule (uso 5 «fonti europee» and uso 6 «documenti societari»): a page is read only when the
site's robots.txt lets our User-Agent read it. No robots.txt (404): allowed. Unreadable (an HTTP error, a status
≥ 400 other than 404, a failed request): not allowed. robots.txt is asked once per site and cache."""

import httpx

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
