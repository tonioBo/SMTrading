"""FRED, the Federal Reserve Bank of St. Louis' economic data (the US part of `get_macro`).

A free key in `.env` (`SMT_FRED_API_KEY`, merged into the config by the gateway, never
stored nor shown); without it the source raises `NotConfigured` and the tool says «non
configurato». One request per series (`fred/series/observations`, newest first, missing
values «.» skipped; `units` pc1 = change on a year, chg = change on the previous period),
each cached an hour; the series are read together (`gather_limited`). `history` reads the past
of one series (`observation_start`) for the night backfill of the «storico dei dati».

Terms (FRED API terms of use): the required notice in every answer (`ATTRIBUTION`), and no
series whose owner keeps the rights: the list holds US public-domain data only (Board of
Governors, Treasury via H.15, BLS, Department of Labor, the St. Louis Fed's own series).
Left out on purpose (`EXCLUDED`): the VIX (Cboe), the ICE BofA credit spreads, Moody's
yields; the St. Louis Fed financial stress index stands for credit stress.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from smtrading.datasources.base import (
    DataSource,
    NotConfigured,
    SourceError,
    cache_read,
    cache_write,
    first_error,
    gather_limited,
    register,
    series_item,
)
from smtrading.storico import dati as storico_dati

OBSERVATIONS_URL = "https://api.stlouisfed.org/fred/series/observations"
SERIES_URL = "https://api.stlouisfed.org/fred/series"
ATTRIBUTION = ("This product uses the FRED® API but is not endorsed or certified by the "
               "Federal Reserve Bank of St. Louis.")
NOT_CONFIGURED = ("FRED non configurato: manca la chiave (pagina Connettori, campo «Chiave API», "
                  "oppure SMT_FRED_API_KEY nel file .env)")
CACHE_TTL_S = 3600
FETCH_LIMIT = 10  # newest observations asked: enough to skip a few missing ones


@dataclass(frozen=True)
class Series:
    id: str
    name: str
    unit: str
    frequency: str
    units: str = "lin"  # FRED transformation: lin | pc1 | chg
    places: int | None = None


SERIES: tuple[Series, ...] = (
    Series("DFF", "Tasso effettivo dei Fed funds", "%", "giornaliera"),
    Series("DGS2", "Rendimento dei titoli di Stato USA a 2 anni", "%", "giornaliera"),
    Series("DGS10", "Rendimento dei titoli di Stato USA a 10 anni", "%", "giornaliera"),
    Series("T10Y2Y", "Pendenza della curva USA (10 anni meno 2 anni)", "punti %", "giornaliera"),
    Series("T10YIE", "Inflazione attesa a 10 anni (dai titoli indicizzati)", "%", "giornaliera"),
    Series("CPIAUCSL", "Inflazione dei prezzi al consumo su un anno", "%", "mensile", "pc1", 2),
    Series("CPILFESL", "Inflazione di fondo su un anno (senza cibo ed energia)", "%", "mensile",
           "pc1", 2),
    Series("UNRATE", "Tasso di disoccupazione", "%", "mensile"),
    Series("PAYEMS", "Nuovi posti di lavoro non agricoli nel mese", "migliaia", "mensile", "chg"),
    Series("ICSA", "Nuove richieste di sussidio di disoccupazione", "persone", "settimanale"),
    Series("STLFSI4", "Indice di stress finanziario della Fed di St. Louis (comprende gli "
           "spread del credito; 0 = normale)", "indice", "settimanale"),
)

# series with third-party rights, never asked (the reason: the owner)
EXCLUDED: dict[str, str] = {
    "VIXCLS": "Cboe", "BAMLH0A0HYM2": "ICE Data Indices", "BAMLC0A0CM": "ICE Data Indices",
    "BAA10Y": "Moody's", "AAA10Y": "Moody's",
}
EXCLUDED_NOTE = ("Esclusi per i diritti di terzi: indice VIX (Cboe), spread delle obbligazioni "
                 "societarie (ICE, Moody's); lo stress del credito è nell'indice STLFSI4.")


def parse_observations(raw: Any) -> list[tuple[str, Decimal]]:
    """(date, value) newest first, the missing values («.») skipped."""
    out = []
    for o in (raw or {}).get("observations") or []:
        try:
            out.append((str(o["date"]), Decimal(str(o["value"]))))
        except (KeyError, TypeError, InvalidOperation):
            continue
    return [x for x in out if x[1].is_finite()]


@register
class Fred(DataSource):
    name = "fred"
    label = "FRED"
    description = ("Dati economici USA della Fed di St. Louis (tassi, curva, inflazione, lavoro, "
                   "stress finanziario); chiave gratuita da inserire qui (o SMT_FRED_API_KEY nel "
                   "file .env)")
    # the key can be entered in the Connectors page like the other providers' keys
    optional_config_fields = ("api_key",)
    capabilities = frozenset({"dati economici USA"})
    default_rate_limit_per_min = 60  # FRED allows 120 a minute
    attribution = ATTRIBUTION

    @classmethod
    def settings_config(cls, settings) -> dict:
        key = settings.fred_api_key.get_secret_value() if settings.fred_api_key else ""
        return {"api_key": key} if key else {}

    def _key(self) -> str:
        key = self.config.get("api_key")
        if not key:
            raise NotConfigured(NOT_CONFIGURED)
        return key

    async def _observations(self, s: Series) -> list[tuple[str, Decimal]]:
        raw = await self._json(OBSERVATIONS_URL, params={
            "series_id": s.id, "api_key": self._key(), "file_type": "json",
            "sort_order": "desc", "limit": FETCH_LIMIT, "units": s.units})
        if not isinstance(raw, dict) or "observations" not in raw:
            raise self.unexpected(f"serie {s.id}")
        return parse_observations(raw)[:2]

    async def history(self, s: Series, start: str) -> list[tuple[str, Decimal]]:
        """Every observation of `s` from `start` (ISO date), oldest first: the night backfill of the «storico dei
        dati» (one request)."""
        raw = await self._json(OBSERVATIONS_URL, params={
            "series_id": s.id, "api_key": self._key(), "file_type": "json",
            "sort_order": "asc", "observation_start": start, "units": s.units})
        if not isinstance(raw, dict) or "observations" not in raw:
            raise self.unexpected(f"serie {s.id}")
        return parse_observations(raw)

    async def ultimo(self, serie: str, units: str) -> tuple[str | None, str, Decimal] | None:
        """(the series' `last_updated`, the newest observation's date, its value in `units`) of any public-domain
        series, not cached: the «dati macro» of the job `informazioni` (two requests). None: no observation."""
        meta = await self._json(SERIES_URL, params={"series_id": serie, "api_key": self._key(), "file_type": "json"})
        if not isinstance(meta, dict) or not meta.get("seriess"):
            raise self.unexpected(f"serie {serie}")
        raw = await self._json(OBSERVATIONS_URL, params={
            "series_id": serie, "api_key": self._key(), "file_type": "json", "sort_order": "desc", "limit": 3,
            "units": units})
        if not isinstance(raw, dict) or "observations" not in raw:
            raise self.unexpected(f"serie {serie}")
        obs = parse_observations(raw)
        if not obs:
            return None
        return (meta["seriess"][0].get("last_updated"), obs[0][0], obs[0][1])

    async def snapshot(self) -> list[dict]:
        """Every series of the list: latest value, date, previous and change; a series that
        does not answer has `error` (all down, or the key refused: SourceError)."""
        self._key()
        refused: list[SourceError] = []  # the key refused: the series not asked yet skip

        async def read(s: Series) -> list[tuple[str, Decimal]]:
            key = f"ds:fred:{s.id}:{s.units}"
            cached = await cache_read(self.redis, key)
            if cached is not None:
                return [(d, Decimal(v)) for d, v in cached]
            if refused:
                raise refused[0]
            try:
                obs = await self._observations(s)
            except SourceError as e:
                if e.status in (400, 401, 403):
                    refused.append(e)
                raise
            await cache_write(self.redis, key, [[d, str(v)] for d, v in obs], CACHE_TTL_S)
            return obs

        results = await gather_limited(SERIES, read)  # together: cold ≈ the slowest one
        for r in results:  # the key: every other series failed the same way
            if isinstance(r, SourceError) and r.status in (400, 401, 403):
                raise r
        first_error(results, keep=(SourceError,))
        out, failed = [], 0
        for s, obs in zip(SERIES, results, strict=True):
            if isinstance(obs, SourceError):
                failed += 1
                out.append({**series_item(s.id, s.name, s.unit, s.frequency, []),
                            "error": "non disponibile"})
                continue
            out.append(series_item(s.id, s.name, s.unit, s.frequency, obs, s.places))
        if failed == len(SERIES):
            raise SourceError("FRED non risponde")
        storico_dati.keep_macro(self.name, out)  # the «storico dei dati», never raises
        return out

    async def health_check(self) -> None:
        await self._observations(SERIES[2])
