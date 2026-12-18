"""The registry of the European sources (spec «Fonti e verifica dei termini», checked on 11/12/2026).

FONTI_BASE are the built-in feeds, each with the outcome of its terms check (`esito_termini`): `consentita` (the
terms clearly allow an automated reader), `dubbia` (unclear: the owner decides; the source stays off until he does).
Company investor-relations feeds (`ir:<codice>`) are added by the owner (`fontieu.feed_ir`), `da_verificare` each:
their terms are his to read. Every source is off by default (`settings`).
Not here, checked again on 18/12/2026 (spec «Fonti italiane»): ANSA (excluded by the owner on 11/12; a switch still
stored for it is ignored: `settings`), Il Sole 24 Ore, Borsa Italiana, eMarket Storage, 1INFO, Banca d'Italia."""

import ipaddress
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

ESITI = ("consentita", "dubbia", "da_verificare")
IR_PREFIX = "ir:"
MAX_IR = 50
OGNI_MIN = 15  # the collection's own interval (`job.RACCOLTA_S`)
ROMA = "Europe/Rome"


@dataclass(frozen=True)
class Fonte:
    codice: str
    nome: str
    url: str
    lingua: str
    paese: str
    termini: str
    esito_termini: str
    simbolo: str | None = None  # a single company's feed: every item is about it
    emittente_nel_titolo: bool = False  # the item title is only the issuer's name (CNMV): «issuer: subject»
    filtro: str | None = None  # what enters the archive (`filtro.FILTRI`); None: everything
    ogni_min: int = OGNI_MIN  # minutes between two readings, when longer than the collection's
    fuso: str | None = None  # the zone of the dates written without one (default UTC)


_CNMV_TERMINI = (
    "Nota legal CNMV: «podrán hacer libre uso privado de la información obtenida directamente de ella»; per gli altri "
    "usi distribuzione o riproduzione «fielmente, sin manipular ni alterar los contenidos». Feed pubblici della pagina "
    "«Canal RSS» (informazione regolamentata di tutti gli emittenti quotati spagnoli). robots.txt: esclude solo "
    "*.shtml. Uso privato: consentito.")

FONTI_BASE: tuple[Fonte, ...] = (
    Fonte("bce_comunicati", "BCE — comunicati, discorsi e interviste", "https://www.ecb.europa.eu/rss/press.html",
          "en", "EU",
          "Note legali BCE: «users of this website may make free use of the information obtained directly from it», "
          "citando la BCE come fonte e senza alterarla. robots.txt: /rss/ non escluso, Crawl-delay 5 (qui una "
          "richiesta ogni 15 minuti).", "consentita"),
    Fonte("cnmv_ip", "CNMV — informazioni privilegiate (emittenti spagnoli)",
          "https://www.cnmv.es/portal/informacion-privilegiada/RSS.asmx/GetNoticiasCNMV", "es", "ES",
          _CNMV_TERMINI, "consentita", emittente_nel_titolo=True),
    Fonte("cnmv_oir", "CNMV — altre informazioni rilevanti (emittenti spagnoli)",
          "https://www.cnmv.es/portal/Otra-Informacion-Relevante/RSS.asmx/GetNoticiasCNMV", "es", "ES",
          _CNMV_TERMINI, "consentita", emittente_nel_titolo=True),
    Fonte("teleborsa", "Teleborsa — titoli seguiti e mercato italiano", "https://news.teleborsa.it/NewsFeed.ashx",
          "it", "IT",
          "Da decidere, due clausole che non vanno d'accordo. Pagina «Feed RSS»: i feed sono offerti per i lettori RSS e "
          "«possono essere usati esclusivamente per fini non commerciali»; ogni altro uso va autorizzato. Termini "
          "generali: «uso personale e non commerciale» e vietati «web scraping», bot o «sistemi automatizzati per "
          "estrarre dati» senza consenso scritto. robots.txt non esclude il feed. Prima di accenderla conviene chiedere "
          "il consenso a Teleborsa. Si tengono solo titolo, link e ora delle notizie sui titoli seguiti o sul mercato "
          "italiano; una lettura ogni 30 minuti. Verificato 18/12/2026.",
          "dubbia", filtro="titoli_o_mercato", ogni_min=30, fuso=ROMA),
    Fonte("istat", "Istat — indicatori economici", "https://www.istat.it/feed/", "it", "IT",
          "Note legali Istat: licenza Creative Commons Attribuzione (CC BY 4.0), «per qualsiasi fine, anche "
          "commerciale», citando la fonte. robots.txt: nessuna esclusione. Solo gli indicatori economici (prezzi, "
          "produzione, fatturato, lavoro, Pil, fiducia). Verificato 18/12/2026.",
          "consentita", filtro="macro_it", ogni_min=30, fuso=ROMA),
)

_CODE = re.compile(r"[a-z0-9][a-z0-9_-]{1,39}")
_LANG = re.compile(r"[a-z]{2}")
_SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,31}")


def _public_https(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or "." not in host or host.endswith((".local", ".internal", ".lan")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return ip.is_global


def fonte_ir(raw: dict[str, Any]) -> Fonte:
    """A company feed from its stored form; ValueError (Italian) when a field is not acceptable."""
    if not isinstance(raw, dict):
        raise ValueError("feed della società non valido")  # noqa: TRY004 - a bad entry, like a bad field
    codice = str(raw.get("codice") or "").strip().lower().removeprefix(IR_PREFIX)
    if not _CODE.fullmatch(codice):
        raise ValueError("codice del feed: lettere minuscole, cifre, - o _ (2–40)")
    nome = " ".join(str(raw.get("nome") or "").split())[:120]
    if not nome:
        raise ValueError("nome del feed mancante")
    url = str(raw.get("url") or "").strip()
    if len(url) > 500 or not _public_https(url):
        raise ValueError("indirizzo del feed: https e su un sito pubblico")
    lingua = str(raw.get("lingua") or "").strip().lower()
    if not _LANG.fullmatch(lingua):
        raise ValueError("lingua: due lettere (it, en, de, fr…)")
    paese = str(raw.get("paese") or "").strip().upper()[:8] or "EU"
    simbolo = str(raw.get("simbolo") or "").strip().upper() or None
    if simbolo is not None and not _SYMBOL.fullmatch(simbolo):
        raise ValueError("simbolo non valido")
    termini = " ".join(str(raw.get("termini") or "").split())[:600] or "Termini da verificare."
    return Fonte(IR_PREFIX + codice, nome, url, lingua, paese, termini, "da_verificare", simbolo)


def fonti_ir(raw: Any) -> list[Fonte]:
    """The stored company feeds still valid (a broken entry is left out, never raises)."""
    out: list[Fonte] = []
    for r in raw if isinstance(raw, list) else []:
        try:
            out.append(fonte_ir(r))
        except ValueError:
            continue
    return out[:MAX_IR]


def ir_dict(f: Fonte) -> dict[str, Any]:
    return {"codice": f.codice.removeprefix(IR_PREFIX), "nome": f.nome, "url": f.url, "lingua": f.lingua,
            "paese": f.paese, "simbolo": f.simbolo, "termini": f.termini}
