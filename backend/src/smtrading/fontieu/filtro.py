"""Which items of a general Italian source enter the archive (pure): every item kept costs one reading of the local
model, so a source with a filter (`Fonte.filtro`) keeps only

- `titoli_o_mercato`: what names a followed title (`simboli.collega`), or whose HEADLINE is about the Italian market
  as a whole (Piazza Affari, the central banks and the rates, the BTP spread, trading halts, Italy's and the euro
  area's main figures); never the day's calendars;
- `macro_it`: the economic indicators of the statistics office, not its other publications.

The sources without a filter keep everything, as before."""

import re
from collections.abc import Iterable

FILTRI = ("titoli_o_mercato", "macro_it")

_CALENDARIO = re.compile(r"^\s*(?:appuntamenti\b|eventi e scadenze|agenda\b)", re.IGNORECASE)
_MERCATO = re.compile(
    r"Piazza Affari|\bFtse ?Mib\b|\bBorsa di Milano|\bBorse europee|\bBorsa Italiana\b|sospes[ei] dalle negoziazioni|"
    r"\bBCE\b|\bLagarde\b|\bFED\b|\bspread\b|\bBTP\b|extraprofitti|\bdazi\b", re.IGNORECASE)
_PAESE = re.compile(r"\bItalia\b|\bIstat\b|\bEurozona\b|\b(?:Zona|Area) Euro\b|Banca d['’]Italia", re.IGNORECASE)
_DATO = re.compile(
    r"\binflazione|prezzi al consumo|\bPIL\b|produzione industriale|fatturato dell['’]industria|disoccupa|\boccupati\b|"
    r"\bPMI (?:manif|serv|comp)|\brating\b|debito pubblico|fiducia (?:dei consumatori|delle imprese)", re.IGNORECASE)
_MACRO = re.compile(
    r"prezzi al consumo|inflazione|prezzi alla produzione|produzione industriale|produzione nelle costruzioni|"
    r"fatturato dell['’]industria|commercio al dettaglio|commercio con l['’]estero|commercio estero|"
    r"\boccupati e disoccupati|fiducia (?:dei consumatori|delle imprese)|conti economici trimestrali|\bpil\b|"
    r"prospettive per l['’]economia|andamento dell['’]economia|retribuzioni contrattuali", re.IGNORECASE)


def tiene(filtro: str | None, titolo: str, simboli: Iterable[str]) -> bool:
    """True when an item enters the archive; an unknown filter keeps nothing."""
    if filtro is None:
        return True
    if filtro == "macro_it":
        return _MACRO.search(titolo) is not None
    if filtro != "titoli_o_mercato" or _CALENDARIO.search(titolo):
        return False
    return bool(list(simboli)) or _MERCATO.search(titolo) is not None or (
        _PAESE.search(titolo) is not None and _DATO.search(titolo) is not None)
