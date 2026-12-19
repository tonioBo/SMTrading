"""Reading one feed: RSS 2.0 or Atom, with the stdlib and the same guards as the crypto feeds
(`marketdata.providers.rssnews`): a document over MAX_FEED_BYTES, declaring entities or carrying an internal DTD
subset is refused before the tree is built. An item without a headline, a http(s) link or a date is skipped (never
an invented one). The summary is plain text, at most 1000 characters; a line break in it becomes « — ».

RSS element names are read in any case: the Spanish regulator CNMV writes `<Channel>`, `<Title>` (and a feed may write
`<ITEM>`); Atom's are namespaced and kept as they are. A feed whose item title is only the issuer's name (CNMV) gets
its headline from `titolo_emittente`: «issuer: subject»."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx

from smtrading.common.rete_pubblica import NonPubblico
from smtrading.fontieu.fonti import _public_https
from smtrading.marketdata.providers.rssnews import (
    MAX_FEED_BYTES,
    _clean_link,
    _FeedError,
    _pub_ts,
    _refuse_declarations,
    _strip_html,
)

# a generic reader: never the project's or the owner's name or address (spec «Fonti»)
USER_AGENT = "lettore-feed/1.0"
TIMEOUT_S = 20.0
MAX_REDIRECTS = 5
ATOM = "{http://www.w3.org/2005/Atom}"


class FeedError(Exception):
    """`guasto`: «connessione» or «server» when the failure is not of the feed itself (`attese`), else None."""

    def __init__(self, msg: str, guasto: str | None = None) -> None:
        super().__init__(msg)
        self.guasto = guasto


@dataclass(frozen=True)
class Voce:
    titolo: str
    link: str
    pubblicata: datetime
    sommario: str | None


def _iso_ts(raw: str | None) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        ts = datetime.fromisoformat(s)
    except ValueError:
        return None
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def _text(el: ET.Element | None) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


_BR = re.compile(r"(?:<br\s*/?>\s*)+", re.IGNORECASE)
_LEADING_TIME = re.compile(r"^\d{1,2}:\d{2}\s+\d{1,2}/\d{1,2}/\d{4}\s*")


def _summary(raw: str | None) -> str | None:
    return _strip_html(_BR.sub(" — ", raw)) if raw else None


def _lower_names(root: ET.Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and not el.tag.startswith("{"):
            el.tag = el.tag.lower()


def titolo_emittente(v: Voce) -> str:
    """The headline of an item whose title is the issuer's name (CNMV): «issuer: subject», the subject being the
    summary without its leading «hh:mm dd/mm/yyyy»; the title alone without a summary."""
    subject = _LEADING_TIME.sub("", v.sommario or "").strip(" —")
    return f"{v.titolo}: {subject}" if subject else v.titolo


def _link(raw: str | None) -> str | None:
    try:
        return _clean_link(raw)
    except ValueError:  # «http://[…»: the item is skipped, the feed is not
        return None


def _rss_ts(raw: str | None, fuso: str | None) -> datetime | None:
    """`_pub_ts`; a date without a zone (or with a zone name not understood, «CET») is in `fuso`, when given."""
    if fuso and raw:
        try:
            naive = parsedate_to_datetime(raw.strip())
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if naive.tzinfo is None and not raw.strip().endswith("-0000"):  # «-0000» is UTC (RFC 5322)
            return naive.replace(tzinfo=ZoneInfo(fuso)).astimezone(UTC)
    return _pub_ts(raw)


def _rss(channel: ET.Element, fuso: str | None = None) -> list[Voce]:
    out = []
    for el in channel.findall("item"):
        titolo = _strip_html(_text(el.find("title"))) or ""
        link = _link(el.findtext("link"))
        # names lower-cased (`_lower_names`), the namespaced ones kept
        ts = _rss_ts(el.findtext("pubdate"), fuso) or _iso_ts(el.findtext("{http://purl.org/dc/elements/1.1/}date"))
        if titolo and link and ts:
            out.append(Voce(titolo, link, ts, _summary(el.findtext("description"))))
    return out


def _atom(root: ET.Element) -> list[Voce]:
    out = []
    for el in root.findall(f"{ATOM}entry"):
        titolo = _strip_html(_text(el.find(f"{ATOM}title"))) or ""
        links = el.findall(f"{ATOM}link")
        href = next((ln.get("href") for ln in links if ln.get("rel", "alternate") == "alternate"), None)
        link = _link(href)
        ts = _iso_ts(el.findtext(f"{ATOM}published")) or _iso_ts(el.findtext(f"{ATOM}updated"))
        summary = el.find(f"{ATOM}summary")
        if summary is None:
            summary = el.find(f"{ATOM}content")
        if titolo and link and ts:
            out.append(Voce(titolo, link, ts, _strip_html(_text(summary)) if summary is not None else None))
    return out


def parse_feed(body: bytes, fuso: str | None = None) -> list[Voce]:
    """The items of a feed; `fuso`: the zone of the dates that do not say theirs (default UTC). FeedError when it is
    not a feed, or when none of its items can be read (the source changed its format)."""
    try:
        _refuse_declarations(body)
    except _FeedError as e:
        raise FeedError(str(e)) from None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise FeedError("XML non valido") from None
    _lower_names(root)
    if root.tag == "rss" and (channel := root.find("channel")) is not None:
        voci, scritte = _rss(channel, fuso), channel.find("item") is not None
    elif root.tag == f"{ATOM}feed":
        voci, scritte = _atom(root), root.find(f"{ATOM}entry") is not None
    else:
        raise FeedError("non è un feed RSS o Atom")
    if scritte and not voci:
        raise FeedError("nessuna voce leggibile: il formato del feed è cambiato?")
    return voci


async def scarica(http: httpx.AsyncClient, url: str) -> bytes:
    """The feed's bytes; FeedError (no URL in the message) on any failure. A redirect is followed only to a public
    https address (never down to http nor into the home network), at most MAX_REDIRECTS."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml"}
    try:
        for _ in range(MAX_REDIRECTS + 1):
            async with http.stream("GET", url, follow_redirects=False, timeout=TIMEOUT_S, headers=headers) as r:
                if r.has_redirect_location:
                    url = str(r.url.join(r.headers["location"]))
                    if not _public_https(url):
                        raise FeedError("rimando a un indirizzo non https o non pubblico")
                    continue
                if r.status_code != 200:
                    raise FeedError(f"HTTP {r.status_code}", "server" if r.status_code >= 500 else None)
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_FEED_BYTES:
                        raise FeedError("feed troppo grande")
                return bytes(body)
        raise FeedError("troppi rimandi")
    except NonPubblico:
        raise FeedError("il nome del sito porta a un indirizzo non pubblico") from None
    except httpx.TransportError as e:
        raise FeedError(f"richiesta non riuscita ({type(e).__name__})", "connessione") from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
        raise FeedError(f"richiesta non riuscita ({type(e).__name__})") from None
