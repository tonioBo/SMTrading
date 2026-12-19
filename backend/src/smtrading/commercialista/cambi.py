"""I cambi del fascicolo: dollari per 1 euro, della BCE giorno per giorno e medi mensili dell'Agenzia delle Entrate.

I cambi BCE stanno in `app_settings` (`commercialista_cambi`: {giorno: cambio}), letti dal portale BCE quando si apre la
pagina e ne manca qualcuno: mai dal worker. Le medie ufficiali sono in `MEDIE_UFFICIALI`, da completare a ogni
provvedimento; per un mese che manca si usa la media dei cambi BCE e lo si dice (`provvisoria`)."""

import asyncio
import logging
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.datasources.ecb import parse_csv
from smtrading.risk.models import AppSetting

log = logging.getLogger(__name__)

CHIAVE = "commercialista_cambi"
CHIESTO = "chiesto_il"  # accanto ai cambi: il giorno dell'ultima risposta della BCE
URL = "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A"
SERIE = "EXR.D.USD.EUR.SP00.A"
ATTESA_S = 30.0  # il 19/12/2026 la BCE ha risposto anche in 10 secondi; si chiede una volta al giorno, dalla pagina
MAX_GIORNI = 7  # oltre, il «giorno precedente più vicino» è un buco nei dati

MESI = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
        "novembre", "dicembre")

# (anno, mese): dollari per euro, il cambio medio che l'Agenzia delle Entrate adotta con un provvedimento. Novembre 2026:
# controllato il 19/12/2026 sulla Banca d'Italia; il provvedimento non è stato trovato in rete, quindi non è citato
MEDIE_UFFICIALI: dict[tuple[int, int], tuple[Decimal, str]] = {
    (2026, 11): (Decimal("1.1064"), "media mensile della Banca d'Italia"),
}


class CambioMancante(Exception):
    """Nessun cambio utilizzabile per quel giorno o mese."""


@dataclass(frozen=True)
class Media:
    valore: Decimal
    fonte: str
    provvisoria: bool


class Cambi:
    def __init__(self, bce: dict[date, Decimal],
                 ufficiali: dict[tuple[int, int], tuple[Decimal, str]] | None = None) -> None:
        self.bce = dict(sorted(bce.items()))
        self.giorni = list(self.bce)
        self.ufficiali = MEDIE_UFFICIALI if ufficiali is None else ufficiali

    def giorno(self, g: date) -> Decimal:
        """Il cambio BCE del giorno o, se manca, dell'ultimo giorno precedente."""
        i = bisect_right(self.giorni, g)
        if i == 0 or (g - self.giorni[i - 1]).days > MAX_GIORNI:
            raise CambioMancante(f"{g:%d/%m/%Y}")
        return self.bce[self.giorni[i - 1]]

    def media(self, anno: int, mese: int, fino: date) -> Media:
        if (anno, mese) in self.ufficiali:
            return Media(*self.ufficiali[anno, mese], False)
        giorni = [g for g in self.giorni if (g.year, g.month) == (anno, mese) and g <= fino]
        if not giorni:
            raise CambioMancante(f"{MESI[mese - 1]} {anno}")
        valore = (sum(self.bce[g] for g in giorni) / len(giorni)).quantize(Decimal("0.0001"), ROUND_HALF_UP)
        in_corso = (fino.year, fino.month) == (anno, mese) and (fino + timedelta(days=1)).month == mese
        return Media(valore, f"media BCE 1–{fino.day} {MESI[mese - 1]}" if in_corso
                     else f"media BCE di {MESI[mese - 1]}", True)


async def leggi_bce(http: httpx.AsyncClient, dal: date) -> dict[date, Decimal]:
    """I cambi dal giorno dato; {} se la BCE non risponde (il fascicolo dice che mancano)."""
    try:
        r = await http.get(URL, params={"startPeriod": dal.isoformat(), "format": "csvdata"},
                           headers={"Accept": "text/csv"})
        r.raise_for_status()
        return {date.fromisoformat(g): v for g, v in parse_csv(r.text).get(SERIE, []) if v > 0}
    except (httpx.HTTPError, ValueError) as e:
        log.warning("cambi BCE non letti: %s", type(e).__name__)
        return {}


async def salvati(session: AsyncSession) -> tuple[dict[date, Decimal], str | None]:
    """I cambi salvati e il giorno dell'ultima risposta della BCE."""
    valori = await session.scalar(select(AppSetting.value).where(AppSetting.key == CHIAVE))
    valori = dict(valori) if isinstance(valori, dict) else {}
    chiesto = valori.pop(CHIESTO, None)
    return {date.fromisoformat(g): Decimal(v) for g, v in valori.items()}, chiesto


def _ultimo_feriale(prima_di: date) -> date:
    g = prima_di - timedelta(days=1)
    while g.weekday() > 4:
        g -= timedelta(days=1)
    return g


async def carica(session: AsyncSession, dal: date, oggi: date, http: httpx.AsyncClient | None = None) -> Cambi:
    """I cambi dal giorno dato, chiesti alla BCE solo se ne mancano e, dopo una risposta, una volta al giorno (nei festivi
    non ne escono). Li salva: l'ultimo commit è di chi chiama, ma durante l'attesa della BCE nessuna transazione è aperta."""
    bce, chiesto = await salvati(session)
    inizio = dal - timedelta(days=MAX_GIORNI)
    if bce and min(bce) <= dal and (max(bce) >= _ultimo_feriale(oggi) or chiesto == oggi.isoformat()):
        return Cambi(bce)
    da = max(bce) if bce and min(bce) <= dal else inizio
    await session.commit()
    if http is not None:
        nuovi = await leggi_bce(http, da)
    else:
        try:
            async with httpx.AsyncClient(timeout=ATTESA_S) as c:
                nuovi = await asyncio.wait_for(leggi_bce(c, da), ATTESA_S)
        except TimeoutError:
            nuovi = {}
    if nuovi:
        bce = (await salvati(session))[0] | nuovi
        valore = {g.isoformat(): str(v) for g, v in sorted(bce.items())} | {CHIESTO: oggi.isoformat()}
        await session.execute(insert(AppSetting).values(key=CHIAVE, value=valore).on_conflict_do_update(
            index_elements=[AppSetting.key], set_={"value": valore}))
    return Cambi(bce)
