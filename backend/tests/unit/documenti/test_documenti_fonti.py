"""Uso 6, the sources: SEC EDGAR's new filings of a symbol (the forms worth reading, since a date), the documents of
a filing (the primary one, plus the press release exhibits EX-99 of an 8-K/6-K) and their text, all through the
`sec_edgar` connector (its User-Agent and spacing); the European issuers' RSS feeds behind robots.txt."""

import asyncio
from datetime import UTC, date, datetime

import httpx
import pytest

from smtrading.common import rete_pubblica
from smtrading.datasources import sec_edgar as sec
from smtrading.documenti import fonti, pdf

CIK = 1234
FOLDER = f"{sec.ARCHIVES}/{CIK}/000123426000001"
SUBMISSIONS = {
    "cik": str(CIK),
    "filings": {"recent": {
        "form": ["4", "8-K", "10-Q", "424B5", "8-K", "SC 13G"],
        "filingDate": ["2026-12-05", "2026-12-04", "2026-11-05", "2026-11-20", "2026-09-01", "2026-12-01"],
        "reportDate": ["", "2026-12-04", "2026-09-30", "", "2026-09-01", ""],
        "acceptanceDateTime": ["", "2026-12-04T16:05:00.000Z", "", "", "", ""],
        "accessionNumber": ["0001234-26-000009", "0001234-26-000001", "0001234-26-000002", "0001234-26-000003",
                            "0001234-26-000004", "0001234-26-000005"],
        "primaryDocument": ["f4.xml", "acme-8k.htm", "acme-10q.htm", "p.htm", "old.htm", "g.htm"],
        "items": ["", "2.02,9.01", "", "", "8.01", ""],
        "primaryDocDescription": ["", "", "", "", "", ""],
    }},
}


class Fake:
    def __init__(self, routes):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        for prefix, (status, body) in self.routes.items():
            if str(req.url).startswith(prefix):
                if isinstance(body, (dict, list)):
                    return httpx.Response(status, json=body)
                return httpx.Response(status, text=body)
        return httpx.Response(404, text="nf")

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture(autouse=True)
def _no_pacing():
    sec.SecEdgar.reset_process_state()


def edgar(routes) -> tuple[sec.SecEdgar, Fake]:
    fake = Fake({sec.TICKERS_URL: (200, {"0": {"cik_str": CIK, "ticker": "ACME", "title": "Acme Corp"}}),
                 sec.SUBMISSIONS_URL.format(cik=CIK): (200, SUBMISSIONS), **routes})
    return sec.SecEdgar({}, fake.client()), fake


async def test_new_sec_filings_of_the_wanted_forms_since_a_date():
    src, fake = edgar({})
    docs = await fonti.documenti_sec(src, "ACME", date(2026, 11, 1))
    assert [(d.tipo, d.data.isoformat()) for d in docs] == [("8-K", "2026-12-04"), ("424B5", "2026-11-20"),
                                                            ("10-Q", "2026-11-05")]
    k = docs[0]
    assert k.simbolo == "ACME" and k.fonte == "sec_edgar" and k.voci == ["2.02", "9.01"]
    assert k.link == f"{sec.ARCHIVES}/{CIK}/000123426000001/acme-8k.htm"
    assert k.chiave == k.link
    assert "Results of Operations" in k.titolo
    assert all("SMTrading" in r.headers["User-Agent"] and "@" not in r.headers["User-Agent"] for r in fake.requests)


async def test_non_us_symbol_has_no_sec_filings():
    src, fake = edgar({})
    assert await fonti.documenti_sec(src, "ENI.MI", date(2026, 1, 1)) == []
    assert fake.requests == []


async def test_text_of_an_8k_reads_primary_and_press_release_exhibits():
    index = {"directory": {"item": [{"name": "acme-8k.htm"}, {"name": "acme-ex991.htm"}, {"name": "ex99-2.htm"},
                                    {"name": "R1.htm"}, {"name": "acme-ex101.htm"}, {"name": "0001234-26-000001.txt"}]}}
    src, fake = edgar({
        f"{FOLDER}/index.json": (200, index),
        f"{FOLDER}/acme-8k.htm": (200, "<p>Item 2.02 Results. See Exhibit 99.1.</p>"),
        f"{FOLDER}/acme-ex991.htm": (200, "<p>Revenue of $1,234.5 million.</p>"),
        f"{FOLDER}/ex99-2.htm": (200, "<p>Slides.</p>"),
    })
    doc = (await fonti.documenti_sec(src, "ACME", date(2026, 12, 1)))[0]
    text = await fonti.testo_sec(src, doc)
    assert "Item 2.02 Results." in text and "Revenue of $1,234.5 million." in text and "Slides." in text
    assert text.index("Item 2.02") < text.index("Revenue")
    asked = [str(r.url) for r in fake.requests]
    assert not any("ex101" in u or "R1.htm" in u for u in asked)


async def test_text_of_a_10q_reads_its_primary_document_only():
    src, fake = edgar({f"{sec.ARCHIVES}/{CIK}/000123426000002/acme-10q.htm": (200, "<p>Quarter</p>")})
    doc = next(d for d in await fonti.documenti_sec(src, "ACME", date(2026, 11, 1)) if d.tipo == "10-Q")
    assert await fonti.testo_sec(src, doc) == "Quarter"
    assert not any("index.json" in str(r.url) for r in fake.requests)


async def test_document_outside_edgar_archives_refused():
    src, _ = edgar({})
    with pytest.raises(ValueError):
        await src.document_text("https://example.com/x.htm")


async def test_document_text_is_capped():
    big = "a" * (sec.MAX_DOC_BYTES + 10)
    src, _ = edgar({f"{FOLDER}/big.htm": (200, big)})
    assert len(await src.document_text(f"{FOLDER}/big.htm")) == sec.MAX_DOC_BYTES


RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>IR</title>
<item><title>Risultati del terzo trimestre</title><link>https://ir.example.it/cs/q3?utm_source=x</link>
<pubDate>Tue, 10 Nov 2026 07:00:00 +0100</pubDate></item>
<item><title>Vecchio comunicato</title><link>https://ir.example.it/cs/old</link>
<pubDate>Tue, 01 Sep 2026 07:00:00 +0100</pubDate></item>
<item><title>Senza data</title><link>https://ir.example.it/cs/nodate</link></item>
</channel></rss>"""


async def test_eu_feed_items_since_a_date_respecting_robots():
    fake = Fake({"https://ir.example.it/robots.txt": (200, "User-agent: *\nDisallow: /private/\n"),
                 "https://ir.example.it/feed.xml": (200, RSS),
                 "https://ir.example.it/cs/q3": (200, "<p>Utile netto 12,5 milioni.</p>")})
    async with fake.client() as http:
        docs = await fonti.documenti_ue(http, "ENI.MI", ["https://ir.example.it/feed.xml"],
                                        datetime(2026, 11, 1, tzinfo=UTC))
        assert [(d.titolo, d.link, d.tipo, d.fonte) for d in docs] == [
            ("Risultati del terzo trimestre", "https://ir.example.it/cs/q3", "comunicato", "comunicati_ue")]
        assert await fonti.testo_ue(http, docs[0]) == "Utile netto 12,5 milioni."
    assert all(r.headers["User-Agent"] == fonti.USER_AGENT for r in fake.requests)


async def test_eu_page_disallowed_by_robots_is_not_read():
    fake = Fake({"https://ir.example.it/robots.txt": (200, "User-agent: *\nDisallow: /\n"),
                 "https://ir.example.it/feed.xml": (200, RSS)})
    async with fake.client() as http:
        assert await fonti.documenti_ue(http, "ENI.MI", ["https://ir.example.it/feed.xml"],
                                        datetime(2026, 11, 1, tzinfo=UTC)) == []
    assert [r.url.path for r in fake.requests] == ["/robots.txt"]


# --- E22 punto 3: the PDFs of a press release ---------------------------------------------------------------------

PAGINA = "https://www.example.it/news/q3"


def test_pdf_links_only_results_of_the_companys_own_site_presentations_first():
    html = """<a href="/docs/report-9M2026.pdf?t=1">Report</a> <a href="/docs/Code%20of%20Business%20Conduct.pdf">Code</a>
    <a href="https://media.example.it/a/EN_Q3_Slides.pdf?attachment=true">Slides</a>
    <a href="https://altro.it/results.pdf">Results</a> <a href="https://example.it.evil.com/results.pdf">Results</a>
    <a href="/docs/CEO-Speech-Q3.pdf">Speech</a> <a href="/docs/foto.pdf">Foto</a>
    <a href="http://127.0.0.1/results.pdf">x</a> <a href="/docs/x.pdf">Quarterly results</a> <a href="http://[bad/r.pdf">"""
    assert fonti.link_pdf(html, PAGINA) == ["https://media.example.it/a/EN_Q3_Slides.pdf?attachment=true",
                                            "https://www.example.it/docs/report-9M2026.pdf?t=1"]


def robots_ok(url, regole="User-agent: *\nAllow: /\n"):
    return {f"{url}/robots.txt": (200, regole)}


async def test_pdf_download_asks_robots_and_stays_on_the_site():
    url = "https://www.example.it/docs/r.pdf"
    async with Fake({**robots_ok("https://www.example.it"), url: (200, "%PDF-x")}).client() as http:
        assert await fonti.scarica_pdf(http, url, PAGINA, {}) == b"%PDF-x"
    fake = Fake({**robots_ok("https://www.example.it", "User-agent: *\nDisallow: /docs/\n"), url: (200, "%PDF-x")})
    async with fake.client() as http:
        with pytest.raises(pdf.PdfNonLeggibile, match="robots"):
            await fonti.scarica_pdf(http, url, PAGINA, {})
    assert [r.url.path for r in fake.requests] == ["/robots.txt"]
    for fuori in ("https://altro.it/r.pdf", "http://169.254.169.254/r.pdf"):
        async with Fake({}).client() as http:
            with pytest.raises(pdf.PdfNonLeggibile, match="fuori"):
                await fonti.scarica_pdf(http, fuori, PAGINA, {})


async def test_pdf_redirect_out_of_the_site_is_not_followed():
    visti = []

    def handler(req):
        visti.append(str(req.url))
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "http://10.0.0.1/r.pdf"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(pdf.PdfNonLeggibile, match="fuori"):
            await fonti.scarica_pdf(http, "https://example.it/r.pdf", PAGINA, {})
    assert not any("10.0.0.1" in u for u in visti)


async def test_pdf_over_the_size_limit_or_missing(monkeypatch):
    monkeypatch.setattr(pdf, "MAX_BYTES", 5)
    base = "https://www.example.it"
    async with Fake({**robots_ok(base), f"{base}/big.pdf": (200, "%PDF-" + "x" * 50)}).client() as http:
        with pytest.raises(pdf.PdfNonLeggibile, match="troppo grande"):
            await fonti.scarica_pdf(http, f"{base}/big.pdf", PAGINA, {})
        with pytest.raises(pdf.PdfNonLeggibile, match="non scaricato"):
            await fonti.scarica_pdf(http, f"{base}/none.pdf", PAGINA, {})


async def test_pdf_that_drips_is_stopped(monkeypatch):
    """PDF_TOTALE_S is of the whole download: a byte now and then never renews it."""
    async def goccia():
        while True:
            yield b"x"
            await asyncio.sleep(0.02)

    def handler(req):
        return httpx.Response(404) if req.url.path == "/robots.txt" else httpx.Response(200, content=goccia())
    monkeypatch.setattr(fonti, "PDF_TOTALE_S", 0.3, raising=False)
    async with asyncio.timeout(5), httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(pdf.PdfNonScaricato, match="troppo lento"):
            await fonti.scarica_pdf(http, "https://example.it/r.pdf", PAGINA, {})


async def test_pdf_of_a_site_at_home_is_refused_even_when_the_page_is_there():
    fake = Fake({})
    async with fake.client() as http:
        with pytest.raises(pdf.PdfNonLeggibile, match="fuori"):
            await fonti.scarica_pdf(http, "http://127.0.0.1/r.pdf", "http://127.0.0.1/news", {})
    assert fake.requests == []


async def test_pdf_client_refuses_a_name_that_leads_home(monkeypatch):
    async def risolvi(_host):
        return ["10.0.0.5"]
    monkeypatch.setattr(rete_pubblica.TrasportoPubblico.__init__, "__kwdefaults__", {"risolvi": risolvi})
    async with fonti.client_pdf() as http:
        with pytest.raises(rete_pubblica.NonPubblico):
            await http.get("https://www.example.it/r.pdf")


# --- the PDFs of other releases («related» boxes; the real addresses of 19/12) ---------------------------------------

CAP = "https://www.capgemini.com/wp-content/uploads/"


@pytest.mark.parametrize(("pagina", "giorno", "pdf", "suo"), [
    ("https://www.capgemini.com/n/", date(2026, 11, 26), CAP + "2026/10/Capgemini_-_2026-10-30-_-2026_Q3_Revenues.pdf", False),
    ("https://www.capgemini.com/n/", date(2026, 11, 26), CAP + "2026/07/Capgemini_-_2026-07-30_-_2026_Half-year_Results.pdf", False),
    ("https://www.capgemini.com/n/", date(2026, 10, 30), CAP + "2026/10/Capgemini_-_2026-10-30-_-2026_Q3_Revenues.pdf", True),
    ("https://www.leonardo.com/n/", date(2026, 11, 5),
     "https://www.leonardo.com/documents/1/2/ComLDO_Risultati%209M2026_05_11_2026_1ENG.pdf?t=1793857914659", True),
    ("https://www.telekom.com/n/", date(2026, 11, 5),
     "https://corporate-media.telekom.com/a/as/EN_261105_Q3%202026_Slides.pdf?attachment=true", True),
    ("https://www.telekom.com/n/", date(2026, 12, 14),
     "https://corporate-media.telekom.com/a/as/EN_261105_Q3%202026_Slides.pdf?attachment=true", False),
    ("https://www.pernod-ricard.com/n/", date(2026, 12, 16),
     "https://www.pernod-ricard.com/files/2026-12/20261216_Result%20dividend.pdf", True),
    # no date in the name: the folder's month, and with none at all the page is believed
    ("https://www.capgemini.com/n/", date(2026, 11, 26), CAP + "2026/07/Half-year_Results.pdf", False),
    ("https://www.capgemini.com/n/", date(2026, 8, 1), CAP + "2026/07/Half-year_Results.pdf", True),
    ("https://press.pirelli.com/n/", date(2026, 11, 5), "https://press.pirelli.com/download/073a/cs-pirelli-9m-results.pdf", True),
])
def test_a_pdf_dated_another_day_belongs_to_another_release(pagina, giorno, pdf, suo):
    assert fonti.link_pdf(f'<a href="{pdf}">Results</a>', pagina, giorno) == ([pdf] if suo else [])
