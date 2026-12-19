"""Other people's sites are on the internet, never in the home network (feeds and robots.txt of uso 5).

- `url_pubblico`: what the address alone says (pure): scheme, a name with a dot that is not a home one, an IP written in
  the usual way and public («127.1», «0x7f.0.0.1», «127.0.0.1.» are not).
- `TrasportoPubblico`: the httpx transport that also looks where the name leads: every address public, or NonPubblico;
  the connection goes to the address checked, so that a second answer of the DNS cannot send it elsewhere, and the
  site's name stays in Host and in TLS. No connection is kept open (two sites may share an address)."""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx

Resolver = Callable[[str], Awaitable[list[str]]]
MAX_INDIRIZZI = 3  # addresses tried before giving up

_DI_CASA = (".local", ".localhost", ".internal", ".intranet", ".lan", ".home", ".home.arpa", ".fritz.box")
_NUMERO = re.compile(r"(?:\d+|0x[0-9a-f]*)")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class NonPubblico(httpx.RequestError):
    """The site's name leads to an address that is not public."""


def ip_pubblico(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        dentro = ip.ipv4_mapped or ip.sixtofour or (
            ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None)
        if dentro is not None:
            return ip_pubblico(dentro)
    return ip.is_global and not ip.is_multicast


def url_pubblico(url: str, schemi: tuple[str, ...] = ("https",)) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if parts.scheme not in schemi or not host:
        return False
    try:
        return ip_pubblico(ipaddress.ip_address(host))
    except ValueError:
        pass
    # a last label that is a number is an IP written another way, never a site
    return "." in host and not host.endswith(_DI_CASA) and not _NUMERO.fullmatch(host.rsplit(".", 1)[1])


async def _risolvi(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


class TrasportoPubblico(httpx.AsyncBaseTransport):
    def __init__(self, dentro: httpx.AsyncBaseTransport | None = None, *, risolvi: Resolver = _risolvi) -> None:
        self._dentro = dentro or httpx.AsyncHTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))
        self._risolvi = risolvi

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        try:
            trovati = [ipaddress.ip_address(a.split("%", 1)[0]) for a in await self._risolvi(host)]
        except (OSError, ValueError) as e:
            raise httpx.ConnectError(f"name not resolved ({type(e).__name__})", request=request) from None
        if not trovati:
            raise httpx.ConnectError("name not resolved", request=request)
        if not all(ip_pubblico(ip) for ip in trovati):
            raise NonPubblico("the name leads to an address that is not public", request=request)
        estensioni = {**request.extensions, "sni_hostname": host}
        indirizzi = sorted(trovati, key=lambda ip: ip.version)[:MAX_INDIRIZZI]  # IPv4 first: containers often lack IPv6
        for i, ip in enumerate(indirizzi):
            try:
                return await self._dentro.handle_async_request(httpx.Request(
                    request.method, request.url.copy_with(host=str(ip)), headers=request.headers,
                    stream=request.stream, extensions=estensioni))
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if i == len(indirizzi) - 1:
                    raise
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        await self._dentro.aclose()
