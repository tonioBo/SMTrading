"""The ECB Data Portal (BCE), no key: the euro-area part of `get_macro`.

SDMX REST, `data/{flow}/{key}?lastNObservations=2&format=csvdata`, one request per group
of series (cached an hour, the groups read together): the ECB key rates (FM, daily), €STR (EST), the AAA government
yield curve at 2 and 10 years (YC), the 10-year government yields of Italy, Germany,
France and Spain (IRS, monthly averages: the «convergence» long-term rates) and the
harmonised inflation of the euro area, total and core (HICP: the 2026 dataflow; the old ICP
stopped at 12/2025). Derived: the AAA curve slope 10y-2y and the spreads IT/FR/ES vs DE.

The ECB's reuse policy asks to cite the source (`ATTRIBUTION`). `history` reads the past of one group
(`startPeriod`) for the night backfill of the «storico dei dati».

The portal sits behind a web firewall that answers an instant 503 to requests that come
too close together (04/12: one group in three failed and the connector stayed «in errore»):
the requests are spaced `MIN_INTERVAL_S` apart and a 503 is tried again after
`RETRY_WAITS_S`; an answer on a later attempt clears that attempt's failure. An answer may
take up to `TIMEOUT_S` (the portal is slow at times: 26 s for the inflation group on 04/12).
"""

import asyncio
import csv
import io
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from smtrading.datasources.base import (
    DataSource,
    SourceError,
    cache_json,
    first_error,
    gather_limited,
    register,
    series_item,
)
from smtrading.storico import dati as storico_dati

BASE_URL = "https://data-api.ecb.europa.eu/service/data"
ATTRIBUTION = "Source: ECB Data Portal (European Central Bank)."
CACHE_TTL_S = 3600

# (dataflow, series key with «+» alternatives): one request each
GROUPS: tuple[tuple[str, str], ...] = (
    ("FM", "D.U2.EUR.4F.KR.DFR+MRR_FR+MLFR.LEV"),
    ("EST", "B.EU000A2X2A25.WT"),
    ("YC", "B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y+SR_10Y"),
    ("IRS", "M.IT+DE+FR+ES.L.L40.CI.0000.EUR.N.Z"),
    ("HICP", "M.U2.N.000000+XEF000.4D0.ANR"),
)
HEALTH_GROUP = GROUPS[1]
MIN_INTERVAL_S = 1.5  # between two requests to the portal
# one answer may take this long: 04/12 the HICP group took 25.9 s and the 15 s of the other
# sources left the connector «in errore» (ReadTimeout) and the group out of the cache
TIMEOUT_S = 45.0
QUICK_FAIL_S = 5.0  # a connection error faster than this is tried again like a 503
RETRY_WAITS_S = (3.0, 8.0)  # before each new attempt after a 503


@dataclass(frozen=True)
class Series:
    id: str
    name: str
    unit: str
    frequency: str
    places: int
    key: str | None = None  # the ECB series key (None: derived)
    minus: tuple[str, str] | None = None  # derived: (a, b) -> a − b


_IRS = "IRS.M.{}.L.L40.CI.0000.EUR.N.Z"
SERIES: tuple[Series, ...] = (
    Series("ECB_DFR", "Tasso BCE sui depositi", "%", "giornaliera", 2,
           "FM.D.U2.EUR.4F.KR.DFR.LEV"),
    Series("ECB_MRO", "Tasso BCE sulle operazioni di rifinanziamento principali", "%",
           "giornaliera", 2, "FM.D.U2.EUR.4F.KR.MRR_FR.LEV"),
    Series("ECB_MLF", "Tasso BCE sulle operazioni di rifinanziamento marginale", "%",
           "giornaliera", 2, "FM.D.U2.EUR.4F.KR.MLFR.LEV"),
    Series("ESTR", "€STR, tasso a un giorno dell'area euro", "%", "giornaliera", 3,
           "EST.B.EU000A2X2A25.WT"),
    Series("EA_AAA_2Y", "Rendimento dei titoli di Stato AAA dell'area euro a 2 anni", "%",
           "giornaliera", 3, "YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y"),
    Series("EA_AAA_10Y", "Rendimento dei titoli di Stato AAA dell'area euro a 10 anni", "%",
           "giornaliera", 3, "YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y"),
    Series("EA_AAA_10Y_2Y", "Pendenza della curva AAA dell'area euro (10 anni meno 2)",
           "punti %", "giornaliera", 3, minus=("EA_AAA_10Y", "EA_AAA_2Y")),
    Series("DE_10Y", "Rendimento del Bund tedesco a 10 anni (media del mese)", "%", "mensile",
           3, _IRS.format("DE")),
    Series("IT_10Y", "Rendimento del BTP a 10 anni (media del mese)", "%", "mensile", 3,
           _IRS.format("IT")),
    Series("FR_10Y", "Rendimento dell'OAT francese a 10 anni (media del mese)", "%", "mensile",
           3, _IRS.format("FR")),
    Series("ES_10Y", "Rendimento del Bonos spagnolo a 10 anni (media del mese)", "%", "mensile",
           3, _IRS.format("ES")),
    Series("IT_DE_10Y", "Spread BTP-Bund a 10 anni", "punti %", "mensile", 3,
           minus=("IT_10Y", "DE_10Y")),
    Series("FR_DE_10Y", "Spread OAT-Bund a 10 anni", "punti %", "mensile", 3,
           minus=("FR_10Y", "DE_10Y")),
    Series("ES_DE_10Y", "Spread Bonos-Bund a 10 anni", "punti %", "mensile", 3,
           minus=("ES_10Y", "DE_10Y")),
    Series("EA_HICP", "Inflazione armonizzata dell'area euro su un anno", "%", "mensile", 1,
           "HICP.M.U2.N.000000.4D0.ANR"),
    Series("EA_HICP_CORE", "Inflazione armonizzata di fondo su un anno (senza energia, cibo, "
           "alcol e tabacco)", "%", "mensile", 1, "HICP.M.U2.N.XEF000.4D0.ANR"),
)


def parse_csv(text: str) -> dict[str, list[tuple[str, Decimal]]]:
    """{series KEY: [(period, value), …] newest first} from an SDMX csvdata answer."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or not {"KEY", "TIME_PERIOD", "OBS_VALUE"} <= set(reader.fieldnames):
        raise ValueError("not an SDMX csv")
    out: dict[str, list[tuple[str, Decimal]]] = {}
    for row in reader:
        try:
            value = Decimal(row["OBS_VALUE"])
        except (InvalidOperation, TypeError):
            continue
        if value.is_finite():
            out.setdefault(row["KEY"], []).append((row["TIME_PERIOD"], value))
    for obs in out.values():
        obs.sort(key=lambda x: x[0], reverse=True)
    return out


def _derive(a: list, b: list) -> list[tuple[str, Decimal]]:
    """a − b on the periods both have, newest first."""
    vb = dict(b)
    return [(p, v - vb[p]) for p, v in a if p in vb]


@register
class Ecb(DataSource):
    name = "ecb"
    label = "BCE"
    description = ("Dati della Banca centrale europea: tassi ufficiali, €STR, rendimenti dei "
                   "titoli di Stato e spread, inflazione armonizzata")
    capabilities = frozenset({"dati economici area euro"})
    default_rate_limit_per_min = 30
    attribution = ATTRIBUTION
    timeout_s = TIMEOUT_S

    def headers(self) -> dict[str, str]:
        return {"Accept": "text/csv"}

    _next_slot: float = 0.0  # shared by every instance: one portal

    async def _pace(self) -> None:
        cls = type(self)
        now = time.monotonic()
        slot = max(now, cls._next_slot)
        cls._next_slot = slot + MIN_INTERVAL_S  # reserved before awaiting: no lock needed
        if slot > now:
            await asyncio.sleep(slot - now)

    async def _group(self, flow: str, key: str, params: dict | None = None) -> dict[str, list]:
        before = self.outcome
        for wait in (*RETRY_WAITS_S, None):
            started = time.monotonic()
            try:
                r = await self._get(f"{BASE_URL}/{flow}/{key}",
                                    params=params or {"lastNObservations": 2, "format": "csvdata"})
                break
            except SourceError as e:
                # a 503, or a connection that broke without an answer (reset, refused, the
                # server closing it: RemoteProtocolError, seen 04/12): tried again; a timeout
                # already used its TIMEOUT_S and is not
                reason = (self.outcome or (True, None))[1] or ""
                dropped = e.status is None and not reason.endswith("Timeout")
                quick = e.status is None and time.monotonic() - started < QUICK_FAIL_S
                if (e.status != 503 and not quick and not dropped) or wait is None:
                    raise
                self.outcome = before  # this attempt's failure is not the read's
                await asyncio.sleep(wait)
        try:
            rows = parse_csv(r.text)
        except ValueError:
            raise self.unexpected(f"serie {flow}") from None
        return {k: [[p, str(v)] for p, v in obs] for k, obs in rows.items()}

    async def history(self, flow: str, start: str) -> dict[str, list[tuple[str, Decimal]]]:
        """The past of one group from `start` (ISO date), as {series id: [(period, value)] newest first},
        the derived series of the group included: the night backfill of the «storico dei dati» (one
        request, spaced and retried like the others)."""
        key = dict(GROUPS)[flow]
        rows = await self._group(flow, key, {"startPeriod": start, "format": "csvdata"})
        obs = {k: [(p, Decimal(v)) for p, v in pts] for k, pts in rows.items()}
        out: dict[str, list[tuple[str, Decimal]]] = {}
        for s in SERIES:
            if s.key is not None and s.key.split(".", 1)[0] == flow and obs.get(s.key):
                out[s.id] = obs[s.key]
            elif s.minus and all(x in out for x in s.minus):
                out[s.id] = _derive(out[s.minus[0]], out[s.minus[1]])
        return out

    async def snapshot(self) -> list[dict]:
        obs: dict[str, list[tuple[str, Decimal]]] = {}

        async def group(g: tuple[str, str]) -> dict[str, list]:
            flow, key = g
            return await cache_json(self.redis, f"ds:ecb:{flow}", CACHE_TTL_S,
                                    lambda: self._group(flow, key))

        results = await gather_limited(GROUPS, group)  # together: cold ≈ the slowest one
        first_error(results, keep=(SourceError,))
        failed = 0
        for rows in results:
            if isinstance(rows, SourceError):
                failed += 1
                continue
            for k, pts in rows.items():
                obs[k] = [(p, Decimal(v)) for p, v in pts]
        if failed == len(GROUPS):
            raise SourceError("BCE non risponde")
        by_id: dict[str, list] = {}
        out = []
        for s in SERIES:
            if s.minus:
                a, b = (by_id.get(x) for x in s.minus)
                pts = _derive(a, b) if a and b else None
            else:
                pts = obs.get(s.key or "")
            if pts is None:
                out.append({**series_item(s.id, s.name, s.unit, s.frequency, []),
                            "error": "non disponibile"})
                continue
            by_id[s.id] = pts
            out.append(series_item(s.id, s.name, s.unit, s.frequency, pts, s.places))
        storico_dati.keep_macro(self.name, out)  # the «storico dei dati», never raises
        return out

    async def health_check(self) -> None:
        await self._group(*HEALTH_GROUP)
