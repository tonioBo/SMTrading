"""The transport for other people's sites: the name is resolved here, refused when any address is not public, and the
connection goes to the very address checked (no second resolution, DNS rebinding), with the site's name kept for TLS."""

import httpx
import pytest

from smtrading.common import rete_pubblica as rp


class Dentro(httpx.AsyncBaseTransport):
    def __init__(self, giu=()):
        self.viste: list[httpx.Request] = []
        self.giu = giu

    async def handle_async_request(self, request):
        self.viste.append(request)
        if request.url.host in self.giu:
            raise httpx.ConnectError("down")
        return httpx.Response(200, text="ok")


def trasporto(indirizzi, **kw):
    async def risolvi(host):
        if isinstance(indirizzi, Exception):
            raise indirizzi
        return indirizzi
    dentro = Dentro(**kw)
    return rp.TrasportoPubblico(dentro, risolvi=risolvi), dentro


async def test_connects_to_the_address_it_checked_with_the_name_for_tls():
    t, dentro = trasporto(["93.184.216.34"])
    async with httpx.AsyncClient(transport=t) as http:
        r = await http.get("https://www.example.org/rss?x=1")
    (req,) = dentro.viste
    assert str(req.url) == "https://93.184.216.34/rss?x=1" and req.headers["host"] == "www.example.org"
    assert req.extensions["sni_hostname"] == "www.example.org"
    assert str(r.url) == "https://www.example.org/rss?x=1"  # a relative redirect is joined to the name


@pytest.mark.parametrize("ip", ["192.168.1.5", "127.0.0.1", "10.8.0.1", "169.254.169.254", "::1", "fd00::1", "224.0.0.1",
                                "::ffff:192.168.1.5", "64:ff9b::c0a8:105", "0.0.0.0"])
async def test_a_public_name_with_a_home_address_is_refused(ip):
    t, dentro = trasporto(["93.184.216.34", ip])
    async with httpx.AsyncClient(transport=t) as http:
        with pytest.raises(rp.NonPubblico):
            await http.get("https://rebind.example/rss")
    assert dentro.viste == []


async def test_the_next_address_when_one_does_not_answer_and_an_unknown_name_is_a_connection_error():
    t, dentro = trasporto(["2606:4700::1111", "93.184.216.34"], giu=("93.184.216.34",))
    async with httpx.AsyncClient(transport=t) as http:
        assert (await http.get("https://a.example/")).text == "ok"
    assert [r.url.host for r in dentro.viste] == ["93.184.216.34", "2606:4700::1111"]  # IPv4 first
    t, _ = trasporto(OSError("no such host"))
    async with httpx.AsyncClient(transport=t) as http:
        with pytest.raises(httpx.ConnectError):
            await http.get("https://a.example/")


async def test_the_sources_client_uses_it():
    from smtrading.fontieu import job
    async with job._client() as http:
        assert isinstance(http._transport, rp.TrasportoPubblico)
