"""Where a call comes from (uso n. 8): safe downloads (https, public hosts only, size caps), text out of HTML / plain
text / PDF, and the recognition of a transcript among an 8-K's EX-99 exhibits on SEC EDGAR."""

import socket

import httpx
import pytest

from smtrading.conferencecall import fonti
from smtrading.conferencecall.fonti import FonteError


def resolver(table):
    async def resolve(host):
        if host not in table:
            raise socket.gaierror("unknown")
        return table[host]
    return resolve


PUBLIC = resolver({"ir.example.com": ["93.184.216.34"], "home.example.com": ["192.168.1.10"],
                   "mixed.example.com": ["93.184.216.34", "10.0.0.1"], "v6.example.com": ["::1"]})


@pytest.mark.parametrize("url", ["http://ir.example.com/a.mp3", "ftp://ir.example.com/a", "https://localhost/a",
                                 "https://127.0.0.1/a", "https://10.1.2.3/a", "https://192.168.60.146/a",
                                 "https://169.254.169.254/latest", "https://home.example.com/a",
                                 "https://mixed.example.com/a", "https://v6.example.com/a",
                                 "https://nowhere.example.com/a", "https://user:pw@ir.example.com/a", "nonsense",
                                 "https://ir.example.com:8443/a"])
async def test_refused_urls(url):
    with pytest.raises(FonteError):
        await fonti.controlla_url(url, resolve=PUBLIC)


async def test_public_https_is_allowed():
    assert await fonti.controlla_url(" https://ir.example.com/q3.mp3 ", resolve=PUBLIC) == "https://ir.example.com/q3.mp3"
    assert await fonti.controlla_url("https://93.184.216.34/x", resolve=PUBLIC) == "https://93.184.216.34/x"


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_download_caps_size_and_sends_a_generic_user_agent():
    seen = {}

    def handler(r):
        seen["ua"] = r.headers["user-agent"]
        seen["cookie"] = r.headers.get("cookie")
        return httpx.Response(200, content=b"x" * 100, headers={"content-type": "audio/mpeg"})

    async with client(handler) as http:
        data, ctype = await fonti.scarica(http, "https://ir.example.com/a.mp3", max_bytes=1000, resolve=PUBLIC)
        assert data == b"x" * 100 and ctype == "audio/mpeg"
        assert seen["ua"] == fonti.USER_AGENT and "@" not in seen["ua"] and seen["cookie"] is None
        with pytest.raises(FonteError, match="troppo grande"):
            await fonti.scarica(http, "https://ir.example.com/a.mp3", max_bytes=50, resolve=PUBLIC)


async def test_download_errors_and_redirects_are_checked_again():
    def handler(r):
        if r.url.path == "/moved":
            return httpx.Response(302, headers={"location": "https://home.example.com/secret"})
        if r.url.path == "/ok-moved":
            return httpx.Response(301, headers={"location": "/final"})
        if r.url.path == "/final":
            return httpx.Response(200, content=b"done", headers={"content-type": "text/plain"})
        return httpx.Response(404)

    async with client(handler) as http:
        with pytest.raises(FonteError, match="HTTP 404"):
            await fonti.scarica(http, "https://ir.example.com/missing", max_bytes=1000, resolve=PUBLIC)
        with pytest.raises(FonteError):  # a redirect to the home network
            await fonti.scarica(http, "https://ir.example.com/moved", max_bytes=1000, resolve=PUBLIC)
        assert (await fonti.scarica(http, "https://ir.example.com/ok-moved", max_bytes=1000,
                                    resolve=PUBLIC))[0] == b"done"


def test_text_out_of_html_and_plain():
    html = (b"<html><head><style>p{}</style><script>var x=1;</script></head><body><p>Operator: Good morning.</p>"
            b"<p>Revenue was $3.2&nbsp;billion.</p><div>Next</div></body></html>")
    t = fonti.testo_da(html, "text/html; charset=utf-8", "https://x/a.htm")
    assert "Operator: Good morning." in t and "Revenue was $3.2 billion." in t
    assert "var x" not in t and "p{}" not in t
    assert fonti.testo_da(b"Ricavi in crescita", "text/plain", "https://x/a.txt") == "Ricavi in crescita"
    assert "Operator" in fonti.testo_da(html, "application/octet-stream", "https://x/ex99.htm")
    with pytest.raises(FonteError):
        fonti.testo_da(b"\x00\x01", "image/png", "https://x/a.png")


def test_empty_pdf_has_no_text():
    import io

    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    with pytest.raises(FonteError, match="nessun testo"):
        fonti.testo_da(buf.getvalue(), "application/pdf", "https://x/a.pdf")


def test_looks_like_a_transcript():
    assert fonti.sembra_trascrizione("Q3 2026 Earnings Call Transcript\n\nOperator: Good day.")
    assert fonti.sembra_trascrizione("Operator: welcome. ... Operator: next question ... Operator: thank you")
    assert not fonti.sembra_trascrizione("Press release: Acme reports third quarter results. Operator margins rose.")


def test_exhibit_names():
    names = ["0001-index.htm", "d123dex991.htm", "ex99-2.htm", "ex-99_1.txt", "R1.htm", "ex991.jpg", "acme-8k.htm"]
    assert fonti.allegati_ex99(names) == ["d123dex991.htm", "ex99-2.htm", "ex-99_1.txt"]


class FakeEdgar:
    def __init__(self, files):
        self.files = files
        self.gets = []

    async def lookup(self, symbol):
        return symbol, 1234, "Acme Corp"

    async def filings(self, cik):
        return [
            {"form": "8-K", "filed": "2026-12-09", "items": ["2.02", "9.01"],
             "link": "https://www.sec.gov/Archives/edgar/data/1234/000123/acme-8k.htm"},
            {"form": "8-K", "filed": "2026-12-08", "items": ["5.02"],
             "link": "https://www.sec.gov/Archives/edgar/data/1234/000122/acme-8k.htm"},
            {"form": "8-K", "filed": "2026-10-01", "items": ["2.02"],
             "link": "https://www.sec.gov/Archives/edgar/data/1234/000100/acme-8k.htm"},
            {"form": "10-Q", "filed": "2026-12-09", "items": [],
             "link": "https://www.sec.gov/Archives/edgar/data/1234/000124/q.htm"},
        ]

    async def _json(self, url, **kw):
        self.gets.append(url)
        assert url.endswith("/000123/index.json"), url
        return {"directory": {"item": [{"name": n} for n in self.files]}}

    async def _get(self, url, **kw):
        self.gets.append(url)
        return httpx.Response(200, content=self.files[url.rsplit("/", 1)[1]],
                              headers={"content-type": "text/html"})


async def test_sec_finds_the_transcript_exhibit():
    from datetime import date

    edgar = FakeEdgar({"acme-8k.htm": b"", "ex991.htm": b"<p>Press release: results</p>",
                       "ex992.htm": b"<p>Earnings Call Transcript</p><p>Operator: Good day.</p>"})
    out = await fonti.trascrizioni_sec(edgar, "ACME", date(2026, 12, 5))
    assert [o["url"] for o in out] == ["https://www.sec.gov/Archives/edgar/data/1234/000123/ex992.htm"]
    assert out[0]["depositato"] == "2026-12-09" and "Operator: Good day." in out[0]["testo"]
    assert not any("000122" in u or "000100" in u or "000124" in u for u in edgar.gets)
