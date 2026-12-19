"""Where uso 6 finds the documents to read (spec 2026-12-11-documenti-societari-design, «Fonti»).

- SEC EDGAR, for US listings (`sec_edgar.sec_symbol`), through the `sec_edgar` connector (its generic User-Agent,
  its spacing under 10 requests a second, its per-minute limit and health): the filings of FORMS since a date
  (`documenti_sec`), and their text (`testo_sec`): the primary document, plus the press release exhibits (EX-99) of an
  8-K/6-K, where the numbers of the results are.
- The European issuers' official press releases (`documenti_ue`, `testo_ue`): RSS 2.0 feeds the owner lists in
  `documenti.fonti_ue`, read only when the site's robots.txt allows our generic User-Agent (an unreadable robots.txt
  answers «no»); behind its own switch, off, and empty by default: no open source with clear terms was found.
- The PDFs a press release links (`link_pdf`, `scarica_pdf`; E22, behind the switch `documenti_pdf`, off): results,
  presentations and reports only, on the company's own site (or a subdomain of it), robots.txt asked for every
  address, redirects included, at most MAX_PDF of them and pdf.MAX_BYTES each.

A `Documento` is identified by (fonte, chiave): the EDGAR link of the primary document, the press release's link."""

import asyncio
import contextlib
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from smtrading.common import robots
from smtrading.common.rete_pubblica import TrasportoPubblico, url_pubblico
from smtrading.datasources import sec_edgar
from smtrading.documenti import pdf
from smtrading.documenti.testo import html_to_text
from smtrading.marketdata.providers.rssnews import RssNewsProvider, _clean_link, _pub_ts

log = logging.getLogger(__name__)

SEC, UE = "sec_edgar", "comunicati_ue"
FORMS = ("8-K", "6-K", "10-Q", "10-K", "424B5")
WITH_EXHIBITS = frozenset({"8-K", "6-K"})
MAX_EXHIBITS = 3
_EX99 = re.compile(r"(?:^|[-_.])(?:d?ex)[-_]?99", re.IGNORECASE)
_DOC_EXT = (".htm", ".html", ".txt")

USER_AGENT = sec_edgar.USER_AGENT
UE_TIMEOUT_S = 15.0
MAX_UE_BYTES = 2_000_000


@dataclass
class Documento:
    simbolo: str
    fonte: str
    chiave: str
    tipo: str
    titolo: str
    data: date
    link: str
    voci: list[str] = field(default_factory=list)

    def meta(self) -> dict[str, Any]:
        return {"simbolo": self.simbolo, "tipo": self.tipo, "voci": self.voci, "titolo": self.titolo,
                "data": self.data.isoformat()}


async def documenti_sec(src: Any, symbol: str, since: date) -> list[Documento]:
    """The filings of FORMS (amendments included) filed on or after `since`, newest first; [] for a symbol that is
    not a US listing (no request) or that EDGAR does not know."""
    if sec_edgar.sec_symbol(symbol) is None:
        return []
    try:
        _ticker, cik, _name = await src.lookup(symbol)
    except LookupError:
        return []
    out = []
    for f in sec_edgar.pick_filings(await src.filings(cik), FORMS, sec_edgar.MAX_FILINGS_KEPT):
        try:
            filed = date.fromisoformat(str(f.get("filed") or "")[:10])
        except ValueError:
            continue
        if filed < since or not f.get("link"):
            continue
        out.append(Documento(simbolo=symbol, fonte=SEC, chiave=f["link"], tipo=f["form"], titolo=f["title"],
                             data=filed, link=f["link"], voci=list(f.get("items") or [])))
    out.sort(key=lambda d: d.data, reverse=True)
    return out


def _exhibits(names: list[str], primary: str) -> list[str]:
    return [n for n in names if n != primary and n.lower().endswith(_DOC_EXT) and _EX99.search(n)][:MAX_EXHIBITS]


async def testo_sec(src: Any, doc: Documento) -> str:
    """The text of the filing: the primary document, then (8-K, 6-K) its EX-99 exhibits."""
    urls = [doc.link]
    if doc.tipo.upper().removesuffix("/A") in WITH_EXHIBITS:
        folder, primary = doc.link.rsplit("/", 1)
        urls += [f"{folder}/{n}" for n in _exhibits(await src.filing_files(doc.link), primary)]
    parts = [html_to_text(await src.document_text(u)) for u in urls]
    return "\n".join(p for p in parts if p)


# --- European press releases --------------------------------------------------------------------------------------


async def _fetch(http: httpx.AsyncClient, url: str) -> httpx.Response:
    return await http.get(url, headers={"User-Agent": USER_AGENT}, timeout=UE_TIMEOUT_S, follow_redirects=True)


async def consentito(http: httpx.AsyncClient, url: str, cache: dict[str, RobotFileParser | None]) -> bool:
    """robots.txt of the site allows our User-Agent to read `url` (`common.robots`: no robots.txt allowed,
    unreadable not)."""
    return await robots.consentito(http, url, cache, user_agent=USER_AGENT, timeout=UE_TIMEOUT_S)


async def documenti_ue(http: httpx.AsyncClient, symbol: str, feeds: list[str], since: datetime,
                       robots: dict | None = None) -> list[Documento]:
    """The press releases of `feeds` published since `since` whose page robots.txt lets us read, newest first. A
    feed that cannot be read is skipped."""
    robots = {} if robots is None else robots
    out: list[Documento] = []
    for feed in feeds:
        if not await consentito(http, feed, robots):
            continue
        try:
            r = await _fetch(http, feed)
            items = RssNewsProvider._parse(r.content[:MAX_UE_BYTES]) if r.status_code < 400 else []
        except Exception as e:  # noqa: BLE001  a bad feed never stops the others
            log.info("documenti: feed %s not read (%s)", feed, type(e).__name__)
            continue
        for el in items:
            title = " ".join((el.findtext("title") or "").split())
            link = _clean_link(el.findtext("link"))
            ts = _pub_ts(el.findtext("pubDate"))
            if not title or link is None or ts is None or ts < since:
                continue
            if not await consentito(http, link, robots):
                continue
            out.append(Documento(simbolo=symbol, fonte=UE, chiave=link, tipo="comunicato", titolo=title[:500],
                                 data=ts.date(), link=link))
    out.sort(key=lambda d: d.data, reverse=True)
    return out


async def pagina_ue(http: httpx.AsyncClient, doc: Documento) -> str:
    """A press release page as it is (HTML); an HTTP failure leaves as httpx.HTTPError."""
    r = await _fetch(http, doc.link)
    r.raise_for_status()
    return r.content[:MAX_UE_BYTES].decode(r.encoding or "utf-8", errors="replace")


async def testo_ue(http: httpx.AsyncClient, doc: Documento) -> str:
    """The text of a press release page; SourceError-free: an HTTP failure leaves as httpx.HTTPError."""
    return html_to_text(await pagina_ue(http, doc))


# --- the PDFs of a press release ------------------------------------------------------------------------------------

MAX_PDF = 2
PDF_TIMEOUT_S = 60.0  # without a byte
PDF_TOTALE_S = 120.0  # of a whole download: 20 MB at 170 KB a second
PDF_REDIRECTS = 3
_PRESENTAZIONE = re.compile(r"presentation|slides?\b|presentazione", re.IGNORECASE)
_RISULTATI = re.compile(r"result|risultat|earnings|financial|report|bilanci|trimestr|semestr|quarter|half[- ]year|"
                        r"\b[1-4]q|q[1-4]|\b[369]m|\b[369]\s?mesi|\bh[12]\b|\bfy\s?\d", re.IGNORECASE)
# of every page's foot, or words to listen to: never the figures
_ALTRO = re.compile(r"conduct|privacy|policy|cookie|statut|bylaws|speech|transcript|sustainab|calendar", re.IGNORECASE)


def e_pdf(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".pdf")


class _Link(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.trovati: list[list[str]] = []  # [href, text]
        self._dentro = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            self._dentro = bool(href)
            if href:
                self.trovati.append([href, ""])

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._dentro = False

    def handle_data(self, data: str) -> None:
        if self._dentro:
            self.trovati[-1][1] += data


def _stesso_sito(url: str, pagina: str) -> bool:
    """`url` is on the page's site or on a subdomain of it («www.» left out)."""
    casa = (urlsplit(pagina).hostname or "").lower().removeprefix("www.")
    host = (urlsplit(url).hostname or "").lower()
    return bool(casa) and (host == casa or host.endswith("." + casa))


GIORNI_PDF = timedelta(days=3)  # between a press release and the day written in its PDF's name
_DATE_NEL_NOME = tuple(re.compile(r"(?<![0-9A-Za-z])" + r + r"(?![0-9A-Za-z])") for r in (
    r"(?P<a>20\d\d)[-_. ]?(?P<m>\d\d)[-_. ]?(?P<g>\d\d)", r"(?P<g>\d\d)[-_. ]?(?P<m>\d\d)[-_. ]?(?P<a>20\d\d)",
    r"(?P<a>\d\d)(?P<m>\d\d)(?P<g>\d\d)"))
_CARTELLA_MESE = re.compile(r"/(20\d\d)/(\d\d)/")


def _di_altro_giorno(url: str, giorno: date) -> bool:
    """The PDF's address carries a date, and none is the press release's: it belongs to another one (the «related»
    boxes of some sites, seen on 19/12). Without a full date in the name, the month of its folder; without that
    either, the page is believed."""
    percorso = unquote(urlsplit(url).path)
    nome = percorso.rsplit("/", 1)[1].replace("_", " ")
    date_lette = []
    for r in _DATE_NEL_NOME:
        for m in r.finditer(nome):
            with contextlib.suppress(ValueError):
                anno = int(m["a"])
                d = date(anno if anno > 99 else 2000 + anno, int(m["m"]), int(m["g"]))
                if abs(d.year - giorno.year) <= 5:  # six digits may be a number, not a day
                    date_lette.append(d)
    if date_lette:
        return all(abs(d - giorno) > GIORNI_PDF for d in date_lette)
    mesi = {(int(a), int(m)) for a, m in _CARTELLA_MESE.findall(percorso)}
    suoi = {((giorno + x).year, (giorno + x).month) for x in (-GIORNI_PDF, timedelta(0), GIORNI_PDF)}
    return bool(mesi) and not mesi & suoi


def link_pdf(html: str, pagina: str, giorno: date | None = None) -> list[str]:
    """The PDFs of results that a press release page of `giorno` links: presentations first, at most MAX_PDF."""
    parser = _Link()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001, S110  a broken page: the links read so far
        pass
    trovati: dict[str, int] = {}
    for href, testo in parser.trovati:
        try:
            url = urljoin(pagina, href.strip())
            if not (e_pdf(url) and url_pubblico(url) and _stesso_sito(url, pagina)):
                continue
            if giorno and _di_altro_giorno(url, giorno):
                continue
            nome = re.sub(r"[-_+.]+", " ", unquote(urlsplit(url).path.rsplit("/", 1)[1])) + " " + testo
        except ValueError:
            continue
        if not _ALTRO.search(nome) and (_PRESENTAZIONE.search(nome) or _RISULTATI.search(nome)):
            trovati.setdefault(url, 0 if _PRESENTAZIONE.search(nome) else 1)
    return sorted(trovati, key=trovati.__getitem__)[:MAX_PDF]


def client_pdf() -> httpx.AsyncClient:
    """The links come from a page: only addresses of the public internet, whatever their name says."""
    return httpx.AsyncClient(transport=TrasportoPubblico())


async def _scarica_pdf(http: httpx.AsyncClient, url: str, pagina: str,
                       robots: dict[str, RobotFileParser | None]) -> bytes:
    try:
        for _ in range(PDF_REDIRECTS + 1):
            if not (url_pubblico(url) and _stesso_sito(url, pagina)):
                raise pdf.PdfNonLeggibile("il PDF porta fuori dal sito della società")
            if not await consentito(http, url, robots):
                raise pdf.PdfNonLeggibile("il sito non permette di leggere il PDF (robots.txt)")
            async with http.stream("GET", url, headers={"User-Agent": USER_AGENT}, timeout=PDF_TIMEOUT_S,
                                   follow_redirects=False) as r:
                if r.has_redirect_location:
                    url = str(r.url.join(r.headers["location"]))
                    continue
                r.raise_for_status()
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > pdf.MAX_BYTES:
                        raise pdf.PdfNonLeggibile(f"PDF troppo grande (oltre {pdf.MAX_BYTES // 1_000_000} MB)")
                return bytes(body)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise pdf.PdfNonScaricato(f"PDF non scaricato ({type(e).__name__})") from None
    raise pdf.PdfNonScaricato("PDF non scaricato (troppi rinvii)")


async def scarica_pdf(http: httpx.AsyncClient, url: str, pagina: str,
                      robots: dict[str, RobotFileParser | None]) -> bytes:
    """The bytes of a PDF of `pagina`'s site; PdfNonLeggibile when it may not, or cannot, be read."""
    try:
        async with asyncio.timeout(PDF_TOTALE_S):
            return await _scarica_pdf(http, url, pagina, robots)
    except TimeoutError:
        raise pdf.PdfNonScaricato("PDF non scaricato (sito troppo lento)") from None
