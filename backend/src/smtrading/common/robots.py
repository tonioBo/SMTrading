"""The robots.txt rule shared by the readers of other people's sites (uso 5 «fonti europee», uso 6 «documenti
societari»): a page is read only when the site's robots.txt lets the User-Agent we send read it.

- no robots.txt (404): allowed;
- unreadable (a failed request, any other status ≥ 400): not allowed;
- robots.txt is asked once per site (scheme and host) and `cache`, with the same User-Agent as the page."""

from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

TIMEOUT_S = 15.0


def _site(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


async def regole(http: httpx.AsyncClient, url: str, cache: dict[str, RobotFileParser | None], *, user_agent: str,
                 timeout: float = TIMEOUT_S) -> RobotFileParser | None:
    """The robots.txt rules of `url`'s site; None when they cannot be read (or `url` is not http(s))."""
    site = _site(url)
    if site is None:
        return None
    if site not in cache:
        try:
            r = await http.get(f"{site}/robots.txt", headers={"User-Agent": user_agent}, timeout=timeout,
                               follow_redirects=True)
        except httpx.HTTPError:
            cache[site] = None
        else:
            if r.status_code == 404:
                rp = RobotFileParser()
                rp.parse([])
                cache[site] = rp
            elif r.status_code >= 400:
                cache[site] = None
            else:
                rp = RobotFileParser()
                rp.parse(r.text.splitlines())
                cache[site] = rp
    return cache[site]


async def consentito(http: httpx.AsyncClient, url: str, cache: dict[str, RobotFileParser | None], *,
                     user_agent: str, timeout: float = TIMEOUT_S) -> bool:
    """robots.txt of the site allows `user_agent` to read `url` (no robots.txt: allowed; unreadable: not)."""
    rp = await regole(http, url, cache, user_agent=user_agent, timeout=timeout)
    return rp is not None and rp.can_fetch(user_agent, url)
