"""The Crypto Fear & Greed Index of alternative.me (`get_sentiment`), no key.

`https://api.alternative.me/fng/?limit=N&format=json`: `{name, data: [{value,
value_classification, timestamp (UTC midnight, seconds), time_until_update}], metadata:
{error}}`, newest first, one value a day (0 = extreme fear, 100 = extreme greed). Read once
an hour (cached `HISTORY` days).

Terms: free, the source must be cited next to the data (`ATTRIBUTION`, in every answer).
"""

from datetime import UTC, datetime
from typing import Any

from smtrading.datasources.base import DataSource, cache_json, register
from smtrading.storico import dati as storico_dati

URL = "https://api.alternative.me/fng/"
ATTRIBUTION = ("Crypto Fear & Greed Index by alternative.me "
               "(https://alternative.me/crypto/fear-and-greed-index/)")
HISTORY = 30  # days asked (and kept): the tool returns at most this many
CACHE_KEY = "ds:feargreed:index"
CACHE_TTL_S = 3600


def parse(raw: Any) -> list[dict]:
    """[{date (UTC), value 0-100, classification}] newest first; ValueError on a bad answer."""
    data = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(data, list):
        raise ValueError("no data list")  # noqa: TRY004 - a bad answer, like a bad value
    out = []
    for row in data:
        try:
            ts = datetime.fromtimestamp(int(row["timestamp"]), UTC)
            value = int(row["value"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"date": ts.date().isoformat(), "value": value,
                    "classification": str(row.get("value_classification") or "")})
    out.sort(key=lambda r: r["date"], reverse=True)
    return out


@register
class FearGreed(DataSource):
    name = "feargreed"
    label = "alternative.me"
    description = ("Indice Fear & Greed delle cripto (alternative.me): da 0, paura estrema, a "
                   "100, avidità estrema; un valore al giorno, con citazione obbligatoria")
    capabilities = frozenset({"sentiment cripto"})
    default_rate_limit_per_min = 10
    attribution = ATTRIBUTION

    async def _history(self) -> list[dict]:
        raw = await self._json(URL, params={"limit": HISTORY, "format": "json"})
        meta = raw.get("metadata") if isinstance(raw, dict) else None
        if isinstance(meta, dict) and meta.get("error"):
            raise self.unexpected("errore nella risposta")
        try:
            rows = parse(raw)
        except ValueError:
            raise self.unexpected("indice") from None
        if not rows:
            raise self.unexpected("nessun valore")
        return rows

    async def index(self, days: int) -> dict:
        """The latest value, the previous day's and the change, the last `days` values."""
        rows = await cache_json(self.redis, CACHE_KEY, CACHE_TTL_S, self._history)
        latest = rows[0]
        prev = rows[1] if len(rows) > 1 else None
        storico_dati.keep_sentiment(lambda: storico_dati.feargreed_rows({"history": rows}))
        return {"value": latest["value"], "classification": latest["classification"],
                "date": latest["date"], "previous": prev["value"] if prev else None,
                "change": latest["value"] - prev["value"] if prev else None,
                "history": rows[:days], "attribution": ATTRIBUTION}

    async def health_check(self) -> None:
        await self._history()
