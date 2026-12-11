"""Where uso 6 finds the documents to read (spec 2026-12-11-documenti-societari-design, «Fonti»).

- SEC EDGAR, for US listings (`sec_edgar.sec_symbol`), through the `sec_edgar` connector (its generic User-Agent,
  its spacing under 10 requests a second, its per-minute limit and health): the filings of FORMS since a date
  (`documenti_sec`), and their text (`testo_sec`): the primary document, plus the press release exhibits (EX-99) of an
  8-K/6-K, where the numbers of the results are.
- The European issuers' official press releases (`documenti_ue`, `testo_ue`): RSS 2.0 feeds the owner lists in
  `documenti.fonti_ue`, read only when the site's robots.txt allows our generic User-Agent (an unreadable robots.txt
  answers «no»); behind its own switch, off, and empty by default: no open source with clear terms was found.

A `Documento` is identified by (fonte, chiave): the EDGAR link of the primary document, the press release's link."""

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from smtrading.datasources import sec_edgar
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
    """robots.txt of the site allows our User-Agent to read `url` (no robots.txt: allowed; unreadable: not)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    site = f"{parts.scheme}://{parts.netloc}"
    if site not in cache:
        try:
            r = await _fetch(http, f"{site}/robots.txt")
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
    rp = cache[site]
    return rp is not None and rp.can_fetch(USER_AGENT, url)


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


async def testo_ue(http: httpx.AsyncClient, doc: Documento) -> str:
    """The text of a press release page; SourceError-free: an HTTP failure leaves as httpx.HTTPError."""
    r = await _fetch(http, doc.link)
    r.raise_for_status()
    return html_to_text(r.content[:MAX_UE_BYTES].decode(r.encoding or "utf-8", errors="replace"))
