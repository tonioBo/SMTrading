"""Eurostat, no key: the country part of `get_macro` for the euro area (inflation, GDP,
unemployment of Germany, Italy, France and the euro area).

The dissemination API (`statistics/1.0/data/<dataset>?…&format=JSON`) answers JSON-stat 2.0:
`id` (the dimensions in order), `size`, `dimension.<id>.category.index`, and `value` as
{flat index: number} with the missing values left out. One request per indicator, the
last `PERIODS` periods of the four areas, cached `CACHE_TTL_S`; each series keeps its two
newest values (a country may publish a month later than the others).

The euro area has a different code in each dataset (`EA` in HICP and GDP, `EA21` in the
monthly unemployment since 2026): every request asks `EA_CODES` and the first found wins.
HICP is the 2026 dataset `prc_hicp_minr` (ECOICOP 2; the old `prc_hicp_manr` stopped at
12/2025). Eurostat's reuse policy asks to cite the source (`ATTRIBUTION`). `history` reads the past of
one indicator (`sinceTimePeriod`) for the night backfill of the «storico dei dati».
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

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

BASE_URL = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data"
ATTRIBUTION = "Source: Eurostat."
CACHE_TTL_S = 6 * 3600
PERIODS = 4
COUNTRIES: tuple[tuple[str, str], ...] = (
    ("DE", "Germania"), ("IT", "Italia"), ("FR", "Francia"), ("EA", "area euro"),
)
EA_CODES = ("EA", "EA21", "EA20")


@dataclass(frozen=True)
class Indicator:
    id: str
    dataset: str
    filters: dict[str, str] = field(hash=False)
    name: str
    unit: str
    frequency: str
    places: int = 1


INDICATORS: tuple[Indicator, ...] = (
    Indicator("HICP", "prc_hicp_minr", {"unit": "RCH_A", "coicop18": "TOTAL"},
              "Inflazione armonizzata su un anno", "%", "mensile"),
    Indicator("GDP_QOQ", "namq_10_gdp",
              {"unit": "CLV_PCH_PRE", "s_adj": "SCA", "na_item": "B1GQ"},
              "PIL, variazione sul trimestre precedente (destagionalizzato)", "%",
              "trimestrale"),
    Indicator("UNEMP", "une_rt_m",
              {"unit": "PC_ACT", "s_adj": "SA", "age": "TOTAL", "sex": "T"},
              "Tasso di disoccupazione (destagionalizzato)", "%", "mensile"),
)


def parse_jsonstat(raw: Any) -> dict[str, list[tuple[str, Decimal]]]:
    """{geo: [(period, value)] newest first, missing values skipped} of an answer whose
    dimensions other than `geo` and `time` have one value each."""
    try:
        ids, sizes = list(raw["id"]), [int(x) for x in raw["size"]]
        dims = raw["dimension"]
        geo_index = dims["geo"]["category"]["index"]
        time_index = dims["time"]["category"]["index"]
        values = raw.get("value") or {}
    except (KeyError, TypeError, ValueError):
        raise ValueError("not JSON-stat") from None
    strides, step = {}, 1
    for dim, size in zip(reversed(ids), reversed(sizes), strict=True):
        strides[dim] = step
        step *= size
    out: dict[str, list[tuple[str, Decimal]]] = {}
    for geo, gi in geo_index.items():
        pts = []
        for period, ti in time_index.items():
            v = values.get(str(gi * strides["geo"] + ti * strides["time"])) \
                if isinstance(values, dict) else None
            if v is None:
                continue
            try:
                d = Decimal(str(v))
            except InvalidOperation:
                continue
            if d.is_finite():
                pts.append((period, d))
        if pts:
            out[geo] = sorted(pts, key=lambda x: x[0], reverse=True)
    return out


@register
class Eurostat(DataSource):
    name = "eurostat"
    label = "Eurostat"
    description = ("Dati Eurostat per Germania, Italia, Francia e area euro: inflazione "
                   "armonizzata, PIL trimestrale, disoccupazione")
    capabilities = frozenset({"dati economici dei paesi europei"})
    default_rate_limit_per_min = 20
    attribution = ATTRIBUTION

    async def _indicator(self, ind: Indicator) -> dict[str, list]:
        geos = [c for c, _ in COUNTRIES if c != "EA"] + list(EA_CODES)
        raw = await self._json(f"{BASE_URL}/{ind.dataset}", params={
            **ind.filters, "geo": geos, "lastTimePeriod": PERIODS, "format": "JSON",
            "lang": "EN"})
        try:
            rows = parse_jsonstat(raw)
        except ValueError:
            raise self.unexpected(f"serie {ind.dataset}") from None
        return {g: [[p, str(v)] for p, v in pts] for g, pts in rows.items()}

    async def history(self, ind: Indicator, since: str) -> dict[str, list[tuple[str, Decimal]]]:
        """The past of one indicator from `since` (a period: «2000-01», «2000-Q1»), as {series id
        (e.g. HICP_IT): [(period, value)] newest first}: the night backfill of the «storico dei dati»."""
        geos = [c for c, _ in COUNTRIES if c != "EA"] + list(EA_CODES)
        raw = await self._json(f"{BASE_URL}/{ind.dataset}", params={
            **ind.filters, "geo": geos, "sinceTimePeriod": since, "format": "JSON", "lang": "EN"})
        try:
            rows = parse_jsonstat(raw)
        except ValueError:
            raise self.unexpected(f"serie {ind.dataset}") from None
        out = {}
        for code, _ in COUNTRIES:
            codes = EA_CODES if code == "EA" else (code,)
            pts = next((rows[c] for c in codes if rows.get(c)), None)
            if pts:
                out[f"{ind.id}_{code}"] = pts
        return out

    async def snapshot(self) -> list[dict]:
        async def indicator(ind: Indicator) -> dict[str, list]:
            return await cache_json(self.redis, f"ds:eurostat:{ind.dataset}", CACHE_TTL_S,
                                    lambda: self._indicator(ind))

        results = await gather_limited(INDICATORS, indicator)  # together: cold ≈ the slowest
        first_error(results, keep=(SourceError,))
        out, failed = [], 0
        for ind, res in zip(INDICATORS, results, strict=True):
            rows = None if isinstance(res, SourceError) else res
            failed += rows is None
            for code, country in COUNTRIES:
                sid, name = f"{ind.id}_{code}", f"{ind.name} · {country}"
                codes = EA_CODES if code == "EA" else (code,)
                pts = next((rows[c] for c in codes if rows and rows.get(c)), None)
                if pts is None:
                    out.append({**series_item(sid, name, ind.unit, ind.frequency, []),
                                "error": "non disponibile"})
                    continue
                obs = [(p, Decimal(v)) for p, v in pts]
                out.append(series_item(sid, name, ind.unit, ind.frequency, obs, ind.places))
        if failed == len(INDICATORS):
            raise SourceError("Eurostat non risponde")
        storico_dati.keep_macro(self.name, out)  # the «storico dei dati», never raises
        return out

    async def health_check(self) -> None:
        await self._indicator(INDICATORS[0])
