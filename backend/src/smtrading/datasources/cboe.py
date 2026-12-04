"""The Cboe VIX index history (`get_sentiment`), no key: daily closes.

Cboe's public CSV `VIX_History.csv` (`DATE,OPEN,HIGH,LOW,CLOSE`, dates MM/DD/YYYY, oldest
first, from 1990; about 0.5 MB): read at most every `CACHE_TTL_S`, the last `KEEP` closes
kept. The answer gives the latest close, the change, the last closes asked and where the
latest close sits in the last year (low, high, percentile).

FRED's VIXCLS copy stays excluded (third-party rights): this is Cboe's own file, cited in
every answer (`ATTRIBUTION`).
"""

import csv
import io
from datetime import datetime
from decimal import Decimal, InvalidOperation

from smtrading.datasources.base import DataSource, _plain, cache_json, register
from smtrading.storico import dati as storico_dati

URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
ATTRIBUTION = ("Source: Cboe Global Markets, VIX® Index daily history. VIX® is a registered "
               "trademark of Cboe Exchange, Inc.")
CACHE_KEY = "ds:cboe:vix"
CACHE_TTL_S = 6 * 3600
KEEP = 252  # about a year of sessions


def parse_csv(text: str) -> list[tuple[str, Decimal]]:
    """[(ISO date, close)] newest first; ValueError when it is not the VIX history."""
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or not {"DATE", "CLOSE"} <= {f.strip() for f in reader.fieldnames}:
        raise ValueError("not the VIX history")
    out = []
    for row in reader:
        try:
            day = datetime.strptime(row["DATE"].strip(), "%m/%d/%Y").date().isoformat()
            close = Decimal(row["CLOSE"].strip())
        except (ValueError, InvalidOperation, AttributeError, KeyError):
            continue
        if close.is_finite():
            out.append((day, close))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def _2(d: Decimal) -> str:
    return _plain(d.quantize(Decimal("0.01")))


@register
class Cboe(DataSource):
    name = "cboe"
    label = "Cboe"
    description = ("Storico giornaliero dell'indice VIX (Cboe): chiusure, variazione e "
                   "posizione nell'ultimo anno")
    capabilities = frozenset({"storico VIX"})
    default_rate_limit_per_min = 6
    attribution = ATTRIBUTION

    async def _closes(self) -> list[list[str]]:
        r = await self._get(URL)
        try:
            rows = parse_csv(r.text)
        except ValueError:
            raise self.unexpected("storico VIX") from None
        if not rows:
            raise self.unexpected("nessuna chiusura")
        return [[d, str(v)] for d, v in rows[:KEEP]]

    async def vix(self, days: int) -> dict:
        rows = [(d, Decimal(v)) for d, v in
                await cache_json(self.redis, CACHE_KEY, CACHE_TTL_S, self._closes)]
        (day, last), prev = rows[0], (rows[1] if len(rows) > 1 else None)
        closes = [v for _, v in rows]
        pct = round(100 * sum(1 for v in closes if v <= last) / len(closes))
        storico_dati.keep_sentiment(lambda: storico_dati.vix_rows(
            {"closes": [{"date": d, "close": v} for d, v in rows[:10]]}))
        return {"value": _2(last), "date": day,
                "previous": _2(prev[1]) if prev else None,
                "change": _2(last - prev[1]) if prev else None,
                "closes": [{"date": d, "close": _2(v)} for d, v in rows[:days]],
                "range": {"days": len(closes), "low": _2(min(closes)), "high": _2(max(closes)),
                          "percentile": pct},
                "attribution": ATTRIBUTION}

    async def health_check(self) -> None:
        await self._closes()
