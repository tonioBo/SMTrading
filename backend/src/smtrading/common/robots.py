"""The robots.txt rule shared by the readers of other people's sites (uso 5 «fonti europee», uso 6 «documenti
societari»): a page is read only when the site's robots.txt lets the User-Agent we send read it.

- no robots.txt (404): allowed;
- unreadable (a failed request, any other status ≥ 400, over MAX_BYTES, a redirect out of the public internet or more
  than MAX_REDIRECTS of them): not allowed; `errori`, when given, gets why for the failures that pass by themselves
  (site → «connessione», «server»);
- robots.txt is asked once per site (scheme and host) and `cache`, with the same User-Agent as the page."""

import asyncio
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from smtrading.common.rete_pubblica import url_pubblico

TIMEOUT_S = 15.0
MAX_BYTES = 1024 * 1024  # RFC 9309: at least 500 KiB
MAX_REDIRECTS = 5


def _site(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


async def _testo(http: httpx.AsyncClient, url: str, user_agent: str, timeout: float) -> tuple[int, str] | None:
    """(status, text) of the robots.txt, redirects followed by hand; None when it is not to be read."""
    for _ in range(MAX_REDIRECTS + 1):
        async with http.stream("GET", url, headers={"User-Agent": user_agent}, timeout=timeout,
                               follow_redirects=False) as r:
            if r.has_redirect_location:
                url = str(r.url.join(r.headers["location"]))
                if not url_pubblico(url, ("http", "https")):
                    return None
                continue
            if r.status_code >= 400:
                return r.status_code, ""
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_BYTES:
                    return None
            return r.status_code, body.decode("utf-8", errors="replace")
    return None


async def regole(http: httpx.AsyncClient, url: str, cache: dict[str, RobotFileParser | None], *, user_agent: str,
                 timeout: float = TIMEOUT_S, errori: dict[str, str] | None = None) -> RobotFileParser | None:
    """The robots.txt rules of `url`'s site; None when they cannot be read (or `url` is not http(s))."""
    site = _site(url)
    if site is None:
        return None
    if site not in cache:
        cache[site] = None
        errori = errori if errori is not None else {}
        try:
            got = await _testo(http, f"{site}/robots.txt", user_agent, timeout)
        except httpx.TransportError:
            errori[site] = "connessione"
        except asyncio.CancelledError:  # the caller's time limit: the site did not answer in time
            errori[site] = "connessione"
            raise
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            pass
        else:
            if got is not None and got[0] >= 500:
                errori[site] = "server"
            elif got is not None and (got[0] == 404 or got[0] < 400):
                rp = RobotFileParser()
                rp.parse(got[1].splitlines())
                cache[site] = rp
    return cache[site]


async def consentito(http: httpx.AsyncClient, url: str, cache: dict[str, RobotFileParser | None], *,
                     user_agent: str, timeout: float = TIMEOUT_S) -> bool:
    """robots.txt of the site allows `user_agent` to read `url` (no robots.txt: allowed; unreadable: not)."""
    rp = await regole(http, url, cache, user_agent=user_agent, timeout=timeout)
    return rp is not None and rp.can_fetch(user_agent, url)
