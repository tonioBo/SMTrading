"""Kalshi (`get_predictions`), public market data, no key: the prices of the US-regulated
prediction markets on the Fed, inflation, jobs, recession, GDP and the stock indexes.

`https://api.elections.kalshi.com/trade-api/v2/events?status=open&with_nested_markets=true
&series_ticker=<S>&limit=<n>`: `{events: [{event_ticker, series_ticker, title, strike_date,
markets: [{ticker, title, yes_sub_title, status, close_time, yes_bid_dollars,
yes_ask_dollars, last_price_dollars, volume_24h_fp, …}]}]}`. Prices are dollar strings on a
0-1 scale (`*_dollars`); older answers had integer cents (`yes_bid`, `yes_ask`,
`last_price`) and an integer `volume_24h`: both are read. A topic is a fixed list of series
(`TOPICS`), the open events of each, soonest first (no date in the code: the series roll by
themselves); one request per series, the topic cached `CACHE_TTL_S`.

Terms (read 02/12/2026): the Kalshi Developer Agreement limits the API to «facilitating a
member's own trading on the Exchange» (members only), forbids caching or storing its data
for any other purpose and sharing it with third parties; the Kalshi Data Terms of Use allow
personal non-commercial use only and expressly forbid using the data with artificial
intelligence tools or models. Reading it for SMTrading's agents is not covered by those
terms: the connector is born OFF (migration 0058, seed) and stays off until the owner
decides; its description on the «Connettori» page says so. When on: market data only, never
an order, low rate, cached. `ATTRIBUTION` cites the source in every answer.
"""

import re
from dataclasses import dataclass
from typing import Any

from smtrading.datasources.base import (
    DataSource,
    cache_json,
    first_error,
    gather_limited,
    register,
)
from smtrading.datasources.predictions import dec, implied, item, rank

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
EVENTS_URL = f"{BASE_URL}/events"
MARKET_URL = "https://kalshi.com/markets/{series}"
ATTRIBUTION = ("Source: Kalshi (https://kalshi.com), public market data; prices of a "
               "regulated exchange, not forecasts. Kalshi Data is provided «as is».")
CACHE_TTL_S = 15 * 60
UNIT = "contratti"


@dataclass(frozen=True)
class Series:
    ticker: str
    events: int = 1  # the next open events read (e.g. the next two Fed meetings)


TOPICS_SERIES: dict[str, tuple[Series, ...]] = {
    "fed": (Series("KXFEDDECISION", 2), Series("KXFED", 1), Series("KXRATECUTCOUNT", 1)),
    "inflazione": (Series("KXCPIYOY", 1), Series("KXCPICORE", 1), Series("KXPCECORE", 1)),
    "lavoro": (Series("KXPAYROLLS", 1), Series("KXU3", 1), Series("KXJOBLESSCLAIMS", 1)),
    "recessione": (Series("KXRECSSNBER", 2),),
    "crescita": (Series("KXGDP", 2),),
    "mercati": (Series("KXINXY", 1), Series("KXNASDAQ100Y", 1)),
}
_MARKDOWN = re.compile(r"\*\*|__")


def _price(m: dict, field: str):
    """A price in dollars (0-1) from `<field>_dollars`, else the legacy integer cents."""
    d = dec(m.get(f"{field}_dollars"))
    if d is not None:
        return d
    cents = dec(m.get(field))
    return cents / 100 if cents is not None else None


def _volume(m: dict):
    for f in ("volume_24h_fp", "volume_24h"):
        d = dec(m.get(f))
        if d is not None:
            return d
    return None


def parse_events(raw: Any, max_events: int) -> list[dict]:
    """The items of the `max_events` soonest open events; ValueError on a bad answer."""
    events = raw.get("events") if isinstance(raw, dict) else None
    if not isinstance(events, list):
        raise ValueError("no events list")  # noqa: TRY004 - a bad answer, like a bad value
    events = [e for e in events if isinstance(e, dict) and isinstance(e.get("markets"), list)]
    events.sort(key=lambda e: str(e.get("strike_date") or e.get("event_ticker") or ""))
    out = []
    for e in events[:max_events]:
        series = str(e.get("series_ticker") or "")
        title = str(e.get("title") or e.get("event_ticker") or "")
        for m in e["markets"]:
            if not isinstance(m, dict) or m.get("status") not in (None, "active", "open"):
                continue
            prob, basis = implied(_price(m, "yes_bid"), _price(m, "yes_ask"),
                                  _price(m, "last_price"))
            if prob is None:
                continue
            q = _MARKDOWN.sub("", str(m.get("title") or title)).strip()
            out.append(item(source="Kalshi", question=q, event=title, prob=prob, basis=basis,
                            volume_24h=_volume(m), unit=UNIT,
                            close=m.get("close_time") or e.get("strike_date"),
                            url=MARKET_URL.format(series=series.lower())))
    return out


@register
class Kalshi(DataSource):
    name = "kalshi"
    label = "Kalshi"
    description = ("Mercati di previsione regolati USA (Kalshi): probabilità implicite dai prezzi "
                   "su Fed, inflazione, lavoro, recessione, PIL e indici di borsa; sola lettura, "
                   "nessun ordine. Nata spenta: i termini di Kalshi riservano i dati a chi fa "
                   "trading su Kalshi e vietano l'uso con l'intelligenza artificiale; si accende "
                   "solo se lo decide Matteo")
    capabilities = frozenset({"mercati di previsione"})
    default_rate_limit_per_min = 20  # a topic is at most three requests, cached 15 minutes
    attribution = ATTRIBUTION

    async def _series(self, s: Series) -> list[dict]:
        raw = await self._json(EVENTS_URL, params={
            "status": "open", "with_nested_markets": "true", "series_ticker": s.ticker,
            "limit": max(s.events, 5)})
        try:
            return parse_events(raw, s.events)
        except ValueError:
            raise self.unexpected(f"serie {s.ticker}") from None

    async def _topic(self, topic: str) -> list[dict]:
        # the topic's series read together (cold ≈ the slowest request)
        results = await gather_limited(TOPICS_SERIES[topic], self._series)
        first_error(results)
        return [m for r in results for m in r]

    async def markets(self, topic: str, limit: int) -> dict:
        """The topic's markets by 24h volume (at most `limit`)."""
        items = await cache_json(self.redis, f"ds:kalshi:{topic}", CACHE_TTL_S,
                                 lambda: self._topic(topic))
        return {"markets": rank(items, limit), "attribution": ATTRIBUTION}

    async def health_check(self) -> None:
        await self._series(TOPICS_SERIES["fed"][0])
