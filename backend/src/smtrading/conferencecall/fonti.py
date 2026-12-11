"""Where a call comes from (uso n. 8; the sources and why each one is allowed: see the spec).

- `controlla_url` / `scarica`: a URL given by the owner or by an agent, downloaded safely: https only, port 443,
  no credentials in the URL, every address of the host public (`ipaddress.is_global`: never the home network, the
  VPN, loopback or the cloud metadata), redirects followed by hand (at most MAX_REDIRECTS) and checked again, a size
  cap read while streaming, a generic User-Agent and no cookie.
- `testo_da`: the text of an HTML page, a plain text or a PDF (pypdf).
- `trascrizioni_sec`: the transcripts some US companies file on SEC EDGAR as an EX-99 exhibit of an 8-K (items 2.02
  results / 7.01 Regulation FD), through the existing `sec_edgar` connector (its pace, rate limit and project
  User-Agent: sec.gov's «Accessing EDGAR data»). Off by default (`settings.FONTI`)."""

import asyncio
import io
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from datetime import date
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

USER_AGENT = "SMTrading research bot (contact via project)"
MAX_AUDIO_BYTES = 300 * 1024 * 1024
MAX_TEXT_BYTES = 5 * 1024 * 1024
MAX_SEC_EXHIBIT_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT_S = 120.0
SEC_ITEMS = frozenset({"2.02", "7.01"})
SEC_MAX_FILES = 4

Resolver = Callable[[str], Awaitable[list[str]]]


class FonteError(Exception):
    """The source cannot be used (a refused URL, a failed download, no text): plain Italian, never retried."""


async def _resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(i[4][0]) for i in infos]


async def controlla_url(url: str, *, resolve: Resolver | None = None) -> str:
    """The URL, stripped, when it may be downloaded; FonteError otherwise."""
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FonteError("indirizzo non valido") from None
    if parts.scheme != "https" or not parts.hostname:
        raise FonteError("serve un indirizzo https")
    if parts.username or parts.password:
        raise FonteError("niente credenziali nell'indirizzo")
    if port not in (None, 443):
        raise FonteError("solo la porta 443")
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".local", ".internal")):
        raise FonteError("indirizzo della rete locale")
    try:
        addrs = [host] if _is_ip(host) else await (resolve or _resolve)(host)
    except (OSError, socket.gaierror):
        raise FonteError("host sconosciuto") from None
    if not addrs:
        raise FonteError("host sconosciuto")
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a.split("%", 1)[0])
        except ValueError:
            raise FonteError("host sconosciuto") from None
        if not ip.is_global:
            raise FonteError("indirizzo della rete locale o riservato")
    return url


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


async def scarica(http: httpx.AsyncClient, url: str, *, max_bytes: int,
                  resolve: Resolver | None = None) -> tuple[bytes, str]:
    """(body, content type) of a checked URL; FonteError on a refused URL, an HTTP error or a body over max_bytes."""
    for _ in range(MAX_REDIRECTS + 1):
        url = await controlla_url(url, resolve=resolve)
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        try:
            async with http.stream("GET", url, headers=headers, follow_redirects=False,
                                   timeout=httpx.Timeout(TIMEOUT_S, connect=10.0)) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                if r.status_code >= 400:
                    raise FonteError(f"download non riuscito (HTTP {r.status_code})")
                size = r.headers.get("content-length")
                if size and size.isdigit() and int(size) > max_bytes:
                    raise FonteError("file troppo grande")
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise FonteError("file troppo grande")
                return bytes(buf), r.headers.get("content-type", "").split(";")[0].strip().lower()
        except httpx.HTTPError as e:
            raise FonteError(f"download non riuscito ({type(e).__name__})") from None
    raise FonteError("troppi reindirizzamenti")


class _Text(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "head", "title"})
    BLOCK = frozenset({"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section",
                       "article", "blockquote", "pre", "hr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.out.append(data)


def _tidy(text: str) -> str:
    lines = [" ".join(line.replace("\xa0", " ").split()) for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def testo_da_html(html: str) -> str:
    p = _Text()
    p.feed(html)
    p.close()
    return _tidy("".join(p.out))


def _decode(data: bytes, ctype: str) -> str:
    m = re.search(r"charset=([\w-]+)", ctype or "", re.IGNORECASE)
    try:
        return data.decode(m.group(1) if m else "utf-8", errors="replace")
    except LookupError:
        return data.decode("utf-8", errors="replace")


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
    except (PyPdfError, ValueError, KeyError, TypeError):
        raise FonteError("PDF non leggibile") from None
    return _tidy(text)


def testo_da(data: bytes, content_type: str, url: str) -> str:
    """The text of a downloaded transcript (HTML, plain text or PDF); FonteError when there is none."""
    ctype = (content_type or "").lower()
    path = urlsplit(url).path.lower()
    head = data[:512].lstrip().lower()
    if "pdf" in ctype or path.endswith(".pdf") or data.startswith(b"%PDF"):
        text = _pdf(data)
    elif "html" in ctype or path.endswith((".htm", ".html")) or head.startswith((b"<!doctype", b"<html", b"<")):
        text = testo_da_html(_decode(data, content_type))
    elif ctype.startswith("text/") or path.endswith(".txt") or ctype in ("", "application/octet-stream"):
        if b"\x00" in data[:4096]:
            raise FonteError("il file non è un testo")
        text = _tidy(_decode(data, content_type))
    else:
        raise FonteError("il file non è un testo, un HTML o un PDF")
    if not text.strip():
        raise FonteError("nessun testo nel documento")
    return text


_OPERATOR = re.compile(r"\boperator\b", re.IGNORECASE)


def sembra_trascrizione(text: str) -> bool:
    """A call's transcript: «transcript» at the top and the operator speaking, or the operator at least 3 times."""
    n = len(_OPERATOR.findall(text))
    return n >= 3 or (n >= 1 and "transcript" in text[:1000].lower())


_EX99 = re.compile(r"ex-?99[\w-]*\.(htm|html|txt)$", re.IGNORECASE)


def allegati_ex99(names: list[str]) -> list[str]:
    return [n for n in names if _EX99.search(n)]


async def trascrizioni_sec(edgar: Any, symbol: str, since: date) -> list[dict[str, Any]]:
    """The transcripts filed by `symbol` on EDGAR since `since`: [{url, testo, depositato, form}], newest first.
    `edgar` is the `sec_edgar` connector (SecEdgar: lookup, filings, _json, _get); its errors pass through."""
    _ticker, cik, _name = await edgar.lookup(symbol)
    out = []
    for f in await edgar.filings(cik):
        if str(f.get("form", "")).upper().removesuffix("/A") != "8-K":
            continue
        try:
            filed = date.fromisoformat(str(f.get("filed")))
        except ValueError:
            continue
        if filed < since or not SEC_ITEMS & set(f.get("items") or []):
            continue
        folder = str(f["link"]).rsplit("/", 1)[0]
        index = await edgar._json(f"{folder}/index.json")
        try:
            names = [str(i["name"]) for i in index["directory"]["item"]]
        except (KeyError, TypeError):
            continue
        for name in allegati_ex99(names)[:SEC_MAX_FILES]:
            url = f"{folder}/{name}"
            r = await edgar._get(url)
            if len(r.content) > MAX_SEC_EXHIBIT_BYTES:
                continue
            try:
                text = testo_da(r.content, r.headers.get("content-type", ""), url)
            except FonteError:
                continue
            if sembra_trascrizione(text):
                out.append({"url": url, "testo": text, "depositato": filed.isoformat(), "form": f["form"]})
    return out
