"""Does a text of the European sources name an instrument? (pure). `newsllm.rules.cited`, the rule of every other news,
also takes a bare ticker: made for English headlines, outside English it finds words («COMUNICA SU INTENCIÓN» is not
SU.PA, «l'AD si dimette» not AD.AS). So, for this provider only:

- `cita` (the linking, over the followed titles): an Italian text → `nomi_it.citato`; in the other languages a ticker
  that is a word or a common abbreviation (PAROLE) counts only with its market («SU.PA», «(ENXTPA: SU)») or by the
  company's name; English as everywhere;
- `cita_modello` (the symbol the model proposes, any instrument of the catalog): the same, and for the titles the
  Italian table does not know the general rule, with the name from a capital letter;
- a fund is never named by its house alone («iShares»)."""

import re
from collections.abc import Callable

from smtrading.fontieu import nomi_it
from smtrading.newsllm import rules

PROVIDER = "fonti_eu"

# words (it, es, pt, fr, de, nl) and abbreviations of these texts, when a ticker is written the same
PAROLE = frozenset(
    ["AL", "ALLA", "ALLE", "ALLO", "BEN", "CHE", "CHI", "CI", "COL", "CON", "COSA", "DA", "DAL", "DEI", "DEL", "DI", "DOVE", "DUE", "ED", "ERA", "FA", "FRA", "GLI", "HA", "HO", "IL", "IN", "IO", "LA", "LE", "LEI", "LO", "LUI", "MA", "MAI", "ME", "MI", "NE", "NEI", "NEL", "NO", "NOI", "NON", "ORA", "ORE", "PER", "PIU", "POI", "QUI", "RE", "SE", "SEI", "SI", "SIA", "SONO", "STA", "SU", "SUI", "SUL", "SUO", "TI", "TRA", "TRE", "TU", "UN", "UNA", "UNO", "VA", "VI", "VIA", "ANTE", "COMO", "DE", "DIA", "DOS", "EL", "EN", "ES", "ESTA", "FIN", "HAN", "HAY", "HOY", "LAS", "LOS", "MAS", "MES", "MUY", "NI", "NOS", "PARA", "POR", "QUE", "SAN", "SER", "SIN", "SOL", "SON", "SUS", "TE", "TRES", "YA", "AO", "AOS", "DAS", "DOS", "EM", "NA", "NOS", "OS", "OU", "PELO", "SEM", "UM", "UMA", "AU", "AUX", "AVEC", "BAS", "CE", "CES", "CIE", "DANS", "DES", "DU", "EST", "ET", "LES", "MAIS", "ON", "PAR", "PAS", "PLUS", "POUR", "QUI", "SA", "SES", "SUR", "UNE", "VIE", "VOS", "AIR", "AB", "ALS", "AM", "AN", "AUF", "AUS", "BEI", "BIS", "DEM", "DEN", "DER", "DIE", "DIES", "EIN", "ER", "FUR", "IM", "IST", "MIT", "NACH", "OB", "SIE", "SO", "UND", "VON", "VOR", "WIE", "WIR", "ZU", "ZUM", "ZUR", "HET", "EEN", "OP", "VAN", "TEN", "TOT", "UIT", "ACE", "ALFA", "ANA", "ARG", "AUTO", "BOL", "CAP", "DOC", "DOM", "EDEN", "HOME", "LAND", "LINK", "LOG", "MAP", "MED", "NOTE", "PAL", "PUB", "RACE", "RED", "REN", "ROSSO", "SOLE", "TIP", "VAR", "VER", "AC", "AD", "ABI", "BC", "BCE", "BG", "BTP", "CA", "CDA", "CEO", "CS", "DG", "EI", "ETF", "FMI", "G", "IA", "IG", "IP", "MB", "MC", "MT", "PA", "PIL", "PM", "PST", "RF", "RI", "RO", "SAS", "SK", "SL", "SPA", "SRL", "TG", "TV", "UE", "UNI"])
_FONDO = re.compile(r"\b(?:ETF|ETC|ETN|UCITS)\b")


def _nome(name: str | None) -> str | None:
    return None if name and _FONDO.search(name) else name


def _fondo_intero(testo: str, name: str | None) -> bool:
    core = rules.name_core(name or "")
    return bool(core) and _nome(name) is None and core in " ".join(rules._plain(testo).split())


def _generale(testo: str, symbol: str, name: str | None, parole: bool) -> bool:
    if _fondo_intero(testo, name):
        return True
    name = _nome(name)
    if not parole or symbol.split(".")[0].split("-")[0] not in PAROLE:
        return rules.cited(testo, symbol, name)
    return bool(rules._name_spans(rules._plain(testo), symbol, name)) or nomi_it.col_mercato(rules.fold(testo), symbol)


def cita(testo: str, symbol: str, name: str | None, lingua: str | None = None) -> bool:
    if lingua == "it":
        return nomi_it.citato(testo, symbol, name)
    return _generale(testo, symbol, name, parole=lingua not in (None, "en"))


def cita_modello(testo: str, symbol: str, name: str | None, lingua: str | None = None) -> bool:
    if lingua != "it" or symbol in nomi_it.NOMI or nomi_it.cronaca(testo):
        return cita(testo, symbol, name, lingua)
    if nomi_it.citato(testo, symbol, name):
        return True
    core = rules.name_core(name or "").split()
    if core and core[0] in nomi_it.PAROLE:
        return False
    if not _generale(testo, symbol, name, parole=True):
        return False
    folded = rules.fold(testo)
    at = rules.citation(testo, symbol, _nome(name))
    return at is None or not folded[at[0]:at[0] + 1].islower()


def per_notizia(provider: str | None, lingua: str | None) -> Callable[[str, str, str | None], bool]:
    """The citation rule of a news item's classification: `rules.cited`, for the European sources `cita_modello`."""
    if provider != PROVIDER:
        return rules.cited
    return lambda testo, symbol, name: cita_modello(testo, symbol, name, lingua)
