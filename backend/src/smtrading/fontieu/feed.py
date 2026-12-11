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

import httpx

from smtrading.marketdata.providers.rssnews import (
    MAX_FEED_BYTES,
    _clean_link,
    _FeedError,
    _pub_ts,
    _refuse_declarations,
    _strip_html,
)

# a generic reader: never the owner's name or address (spec «Fonti»)
USER_AGENT = "SMTrading-lettore-feed/1.0"
TIMEOUT_S = 20.0
ATOM = "{http://www.w3.org/2005/Atom}"


class FeedError(Exception):
    pass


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


def _rss(channel: ET.Element) -> list[Voce]:
    out = []
    for el in channel.findall("item"):
        titolo = _strip_html(_text(el.find("title"))) or ""
        link = _clean_link(el.findtext("link"))
        ts = _pub_ts(el.findtext("pubdate"))  # names lower-cased (`_lower_names`) or _iso_ts(el.findtext("{http://purl.org/dc/elements/1.1/}date"))
        if titolo and link and ts:
            out.append(Voce(titolo, link, ts, _summary(el.findtext("description"))))
    return out


def _atom(root: ET.Element) -> list[Voce]:
    out = []
    for el in root.findall(f"{ATOM}entry"):
        titolo = _strip_html(_text(el.find(f"{ATOM}title"))) or ""
        links = el.findall(f"{ATOM}link")
        href = next((ln.get("href") for ln in links if ln.get("rel", "alternate") == "alternate"), None)
        link = _clean_link(href)
        ts = _iso_ts(el.findtext(f"{ATOM}published")) or _iso_ts(el.findtext(f"{ATOM}updated"))
        summary = el.find(f"{ATOM}summary")
        if summary is None:
            summary = el.find(f"{ATOM}content")
        if titolo and link and ts:
            out.append(Voce(titolo, link, ts, _strip_html(_text(summary)) if summary is not None else None))
    return out


def parse_feed(body: bytes) -> list[Voce]:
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
        return _rss(channel)
    if root.tag == f"{ATOM}feed":
        return _atom(root)
    raise FeedError("non è un feed RSS o Atom")


async def scarica(http: httpx.AsyncClient, url: str) -> bytes:
    """The feed's bytes; FeedError (no URL in the message) on any failure."""
    try:
        async with http.stream("GET", url, follow_redirects=True, timeout=TIMEOUT_S,
                               headers={"User-Agent": USER_AGENT,
                                        "Accept": "application/rss+xml, application/atom+xml, application/xml"}) as r:
            if r.status_code != 200:
                raise FeedError(f"HTTP {r.status_code}")
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_FEED_BYTES:
                    raise FeedError("feed troppo grande")
            return bytes(body)
    except httpx.HTTPError as e:
        raise FeedError(f"richiesta non riuscita ({type(e).__name__})") from None
