"""The gate between the texts from outside and the Claude agents: every answer of a tool of STRUMENTI goes through
`proteggi` (called once, by `mcp.runtime`) before the agent sees it.

A suspicious item (`schemi.controlla` on its texts, or a headline `registro` blocks: the news' body text read by
`job`; never the local model's flag alone) is never shown and never dropped: its texts become null, its headline AVVISO, and
`testo_trattenuto` true; time, source, symbols, numbers and the fixed words of the classification (tipo, grave,
direzione…) stay, so the agent knows that the item exists. Its link goes too: the page has the same text.

What an «item» is: a dict inside a list (a news, a post, a filing); elsewhere the smallest dict holding the text; a
string of a list is withheld alone. The root's own `note` is SMTrading's and is not read.

A text the owner released (`registro.libera`) is read again, word for word as released (or cut shorter by a tool):
another text under the same headline is checked as any other.

A registro that cannot be read or written never stops the patterns; an error of the patterns themselves fails the
call (INTERNAL) rather than letting the text through. The switch `protezione_testi` (on by default) turns all off."""

import hashlib
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from types import MappingProxyType
from typing import Any
from urllib.parse import unquote

from smtrading.protezione import schemi
from smtrading.storico.dati import normal_title

log = logging.getLogger(__name__)

AVVISO = "testo trattenuto: possibili istruzioni nascoste"
STRUMENTI = frozenset({
    "get_news", "get_news_world", "get_news_history", "get_news_europa", "get_digest", "get_document_cards",
    "get_company_filings", "get_company_links", "get_central_banks", "get_earnings_brief", "get_call_summary",
    "get_social_mood", "get_predictions", "get_sentiment_history", "get_events_history", "get_economic_calendar",
    "get_insider_trades"})
TITOLI = ("headline", "title", "titolo", "notizia", "question", "estratto", "testo", "fatto")
_LINK = frozenset({"link", "url", "source_url", "href"})
_FONTI = ("source", "fonte", "site", "domain", "provider")
_TEMPI = ("ts", "published_at", "seen_at", "ora", "data", "date")
_NOTE = frozenset({"note", "nota", "attribution"})
_CODICE = re.compile(r"[\w.:+%&/^=,-]{1,40}")  # a ticker, a number, a time, a fixed word: never a sentence
_CACHE_MAX = 2000


@dataclass(frozen=True)
class Trovato:
    """A withheld item, for `registro`."""
    impronta: str
    motivi: tuple[str, ...]
    titolo: str | None
    estratto: str
    fonte: str | None = None
    link: str | None = None
    simboli: list[str] = field(default_factory=list)
    pubblicata: str | None = None


@dataclass(frozen=True)
class Noto:
    """What `registro` knows of the headlines of an answer, by fingerprint."""
    bloccati: Mapping[str, frozenset[str]] = MappingProxyType({})  # the sources (`fonte`) that had the bad text
    liberati: Mapping[str, str] = MappingProxyType({})  # the text the owner released
    conosciute: frozenset[str] = frozenset()  # sources with a history: a copied headline does not hide theirs

    def blocca(self, chiave: str, da: str | None) -> bool:
        if chiave not in self.bloccati:
            return False
        f = fonte(da)
        return f in self.bloccati[chiave] or f not in self.conosciute


def fonte(nome: str | None) -> str:
    return " ".join((nome or "").lower().split())


def _piatto(testo: str) -> str:
    return " ".join(schemi.normale(schemi.leggibile(testo)).split())


def coperto(testo: str, liberato: str | None) -> bool:
    """`testo` is the released text, or a part of it."""
    parte = _piatto(testo).rstrip(" .…")
    return bool(liberato and parte) and parte in _piatto(liberato)


def impronta(titolo: str) -> str:
    """The fingerprint of a headline, whatever its case, accents and punctuation."""
    return hashlib.sha256((normal_title(titolo) or titolo.strip().lower()).encode()).hexdigest()


@lru_cache(maxsize=8192)
def _breve(testo: str) -> tuple[str, ...]:
    return schemi.controlla(testo)


def _motivi(chiave: str | None, testo: str) -> tuple[str, ...]:
    if chiave in _LINK:
        parole = re.sub(r"[-_+/.=&?]+", " ", unquote(testo))
        return tuple(m for m in _breve(parole[:_CACHE_MAX]) if m not in ("blocco_codificato", "caratteri_invisibili"))
    if len(testo) <= 40 and " " not in testo and testo.isascii():
        return ()
    return _breve(testo) if len(testo) <= _CACHE_MAX else schemi.controlla(testo)


def _titolo(d: dict) -> tuple[str, str] | None:
    for k in TITOLI:
        if isinstance(d.get(k), str) and d[k].strip():
            return k, d[k]
    return None


def _testi(d: dict, dentro: bool) -> list[tuple[str, str]]:
    """The (key, text) of a dict; `dentro`: those of its nested dicts too (an item of a list is one thing)."""
    out: list[tuple[str, str]] = []
    for k, v in d.items():
        if isinstance(v, str):
            out.append((k, v))
        elif dentro and isinstance(v, dict):
            out += _testi(v, True)
    return out


def _resta(chiave: str, v: str) -> bool:
    """A text an agent may still see of a withheld item."""
    if chiave in _LINK or chiave in TITOLI:
        return False
    if _CODICE.fullmatch(v) and v.count("_") + v.count("-") <= 4:
        return True
    return chiave in _FONTI and len(v) <= 80 and not schemi.controlla(v)


def _neutro(d: dict, *, primo: bool = True) -> dict:
    t = _titolo(d) if primo else None
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, str):
            out[k] = AVVISO if t and k == t[0] else (v if _resta(k, v) else None)
        elif isinstance(v, dict):
            out[k] = _neutro(v, primo=False)
        elif isinstance(v, list):
            out[k] = [x for x in v if not isinstance(x, str) or _resta("", x)]
        else:
            out[k] = v
    if primo:
        if t is None:
            out["avviso"] = AVVISO
        out["testo_trattenuto"] = True
    return out


def _lista(d: dict, *chiavi: str) -> list[str]:
    for k in chiavi:
        v = d.get(k)
        if isinstance(v, list):
            return [str(x)[:32] for x in v if isinstance(x, str)][:20]
        if isinstance(v, str) and v:
            return [v[:32]]
    return []


def _primo(d: dict, chiavi: tuple[str, ...]) -> str | None:
    return next((str(d[k]) for k in chiavi if isinstance(d.get(k), str) and d[k]), None)


def _trovato(d: dict, motivi: set[str], testi: list[str]) -> Trovato:
    t = _titolo(d)
    titolo = t[1] if t else None
    estratto = "\n".join(dict.fromkeys(testi)) or titolo or ""
    return Trovato(impronta=impronta(titolo or estratto), motivi=tuple(sorted(motivi)), titolo=titolo,
                   estratto=estratto, fonte=_primo(d, _FONTI), link=_primo(d, tuple(_LINK)),
                   simboli=_lista(d, "symbols", "simboli", "symbol", "simbolo"), pubblicata=_primo(d, _TEMPI))


def _visita(x: Any, noto: Noto, trovati: list[Trovato], *, voce: bool = False, radice: bool = False,
            liberato: str = "") -> Any:
    if isinstance(x, list):
        out = []
        for v in x:
            if isinstance(v, str):
                if (m := _motivi(None, v)) and not coperto(v, liberato or noto.liberati.get(impronta(v))):
                    trovati.append(Trovato(impronta(v), m, None, v))
                    v = AVVISO
                out.append(v)
            else:
                out.append(_visita(v, noto, trovati, voce=True, liberato=liberato))
        return out
    if not isinstance(x, dict):
        return x
    motivi: set[str] = set()
    colpiti: list[str] = []
    t = _titolo(x)
    chiave = impronta(t[1]) if t else None
    if chiave in noto.liberati:
        liberato = noto.liberati[chiave]
    for k, v in _testi(x, voce):
        if radice and k in _NOTE:
            continue
        if (m := _motivi(k, v)) and not coperto(v, liberato):
            motivi |= set(m)
            colpiti.append(v)
    if motivi and t is None and (testo := noto.liberati.get(impronta("\n".join(dict.fromkeys(colpiti))))):
        motivi, liberato = set(), testo
    if motivi or (chiave and noto.blocca(chiave, _primo(x, _FONTI))):
        trovati.append(_trovato(x, motivi, colpiti))
        x = _neutro(x)
    return {k: _visita(v, noto, trovati, liberato=liberato) if isinstance(v, (dict, list)) else v
            for k, v in x.items()}


def filtra(payload: Any, noto: Noto = Noto()) -> tuple[Any, list[Trovato]]:
    """(the answer an agent may read, what was withheld)."""
    trovati: list[Trovato] = []
    return _visita(payload, noto, trovati, radice=True), trovati


def fonti(payload: Any) -> set[str]:
    """The sources named in the answer."""
    if isinstance(payload, list):
        return {f for v in payload for f in fonti(v)}
    if not isinstance(payload, dict):
        return set()
    f = _primo(payload, _FONTI)
    return ({f} if f else set()).union(*(fonti(v) for v in payload.values() if isinstance(v, (dict, list))))


def impronte(payload: Any) -> set[str]:
    """The fingerprints of every headline in the answer (what `registro` is asked about)."""
    out: set[str] = set()
    if isinstance(payload, list):
        for v in payload:
            out |= impronte(v)
    elif isinstance(payload, dict):
        if t := _titolo(payload):
            out.add(impronta(t[1]))
        for v in payload.values():
            if isinstance(v, (dict, list)):
                out |= impronte(v)
    return out


async def proteggi(sessionmaker: Any, strumento: str, payload: Any) -> Any:
    """`payload` (JSON-ready) of `strumento` as the agent may read it; other tools: untouched."""
    if strumento not in STRUMENTI:
        return payload
    from smtrading.protezione import registro

    noto = Noto()
    try:
        async with sessionmaker() as s:
            if not await registro.acceso(s):
                return payload
            noto = await registro.leggi(s, impronte(payload), fonti(payload))
    except Exception:  # the patterns do not need the database
        log.warning("protezione: registro not readable, patterns only", exc_info=True)
    out, trovati = filtra(payload, noto)
    if trovati:
        try:
            async with sessionmaker() as s:
                # a text without a headline is known by itself: found, then asked about
                altri = {t.impronta for t in trovati} - impronte(payload)
                if altri and (liberi := (await registro.leggi(s, altri)).liberati):
                    out, trovati = filtra(payload, replace(noto, liberati={**noto.liberati, **liberi}))
                await registro.trattenuti(s, strumento, trovati)
                await s.commit()
        except Exception:  # withheld anyway
            log.warning("protezione: %d withheld items not recorded", len(trovati), exc_info=True)
    return out


__all__ = ["AVVISO", "STRUMENTI", "Noto", "Trovato", "filtra", "impronta", "impronte", "proteggi"]
