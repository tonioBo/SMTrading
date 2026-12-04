"""Polymarket (`get_predictions`), read-only Gamma API, no key: the prices of Polymarket's
prediction markets on the Fed, inflation, jobs, recession, GDP and the stock markets.

Two reads, both `[{slug, title, endDate, markets: [{question, outcomes, outcomePrices,
bestBid, bestAsk, lastTradePrice, volume24hr, endDate, active, closed}]}]` (`outcomes` and
`outcomePrices` are JSON strings, e.g. "[\"Yes\", \"No\"]"):
- `https://gamma-api.polymarket.com/events?tag_slug=<tag>&active=true&closed=false
  &order=volume24hr&ascending=false&limit=<n>` (a tag: fed-rates, inflation, gdp, …);
- `https://gamma-api.polymarket.com/public-search?q=<words>&events_status=active` (`{events}`)
  for what has no tag of its own (recession, largest company).
Tags mix countries: a topic keeps the events whose title matches its `include` pattern and
not `exclude` (other countries, daily up/down coin flips). No date in the code: the markets
roll by themselves. One to two requests a topic, cached `CACHE_TTL_S`.

Polymarket and Italy: the site is blocked in Italy by ADM (the Customs and Monopolies
Agency) since 27/07/2026; its terms list Italy among the countries where trading is
restricted and forbid scraping the Site. SMTrading never trades there and never reads the
site: it reads the public API at a low rate (cached 15 minutes). The owner accepted this
(Matteo, 02/12/2026) and the connector can be switched off on the «Connettori» page at any
time (the tool then answers with Kalshi alone, saying Polymarket is off).
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from smtrading.datasources.base import (
    DataSource,
    cache_json,
    first_error,
    gather_limited,
    register,
)
from smtrading.datasources.predictions import dec, implied, item, rank
from smtrading.storico import dati as storico_dati

BASE_URL = "https://gamma-api.polymarket.com"
EVENTS_URL = f"{BASE_URL}/events"
SEARCH_URL = f"{BASE_URL}/public-search"
EVENT_URL = "https://polymarket.com/event/{slug}"
ATTRIBUTION = ("Source: Polymarket (https://polymarket.com), public Gamma API, read only; "
               "prices of a crypto prediction market, not forecasts.")
CACHE_TTL_S = 15 * 60
EVENTS_PER_READ = 20
UNIT = "USD"

_FOREIGN = (r"japan|china|chinese|brazil|canada|argentin|mexico|korea|india|australia|turkey|"
            r"\buk\b|united kingdom|britain|german|euro ?(zone|area)|france|french|\bital(y|ian)\b|"
            r"spain|russia|swiss|sweden|norway|\becb\b|\bboe\b|\bboj\b")


@dataclass(frozen=True)
class Topic:
    tags: tuple[str, ...] = ()
    searches: tuple[str, ...] = ()
    include: str = ""
    exclude: str = _FOREIGN


TOPICS_QUERIES: dict[str, Topic] = {
    "fed": Topic(tags=("fed-rates",),
                 include=r"\bfed\b|fomc|federal reserve|rate (cut|hike)"),
    "inflazione": Topic(tags=("inflation",), include=r"inflation|\bcpi\b|\bpce\b"),
    "lavoro": Topic(tags=("unemployment",), searches=("jobs",),
                    include=r"\bjobs?\b|payroll|unemployment|jobless"),
    "recessione": Topic(searches=("recession",), include=r"recession"),
    "crescita": Topic(tags=("gdp",), include=r"\bgdp\b", exclude=_FOREIGN + r"|world"),
    "mercati": Topic(tags=("sp-500",), searches=("largest company",),
                     include=r"s&p 500|\bspx\b|nasdaq|\bndx\b|largest company",
                     exclude=_FOREIGN + r"|up or down|opens up|added to|\b(2nd|3rd)\b"),
}


def _list(v: Any) -> list:
    """A JSON-string list (`outcomes`, `outcomePrices`) or a list."""
    if isinstance(v, list):
        return v
    if isinstance(v, str):
        try:
            out = json.loads(v)
        except ValueError:
            return []
        return out if isinstance(out, list) else []
    return []


def market_item(event: dict, m: dict) -> dict | None:
    if not isinstance(m, dict) or m.get("closed") is True or m.get("active") is False:
        return None
    outcomes = _list(m.get("outcomes"))
    prices = _list(m.get("outcomePrices"))
    last = dec(m.get("lastTradePrice"))
    first = dec(prices[0]) if prices else None
    ask = dec(m.get("bestAsk"))
    bid = dec(m.get("bestBid"))
    if bid is None and ask is not None:
        bid = Decimal(0)  # no bid in the book: the book's bottom
    prob, basis = implied(bid, ask, last or first)
    if prob is None:
        return None
    return item(source="Polymarket", question=str(m.get("question") or event.get("title") or ""),
                event=str(event.get("title") or ""), prob=prob, basis=basis,
                volume_24h=dec(m.get("volume24hr")), unit=UNIT,
                close=m.get("endDate") or event.get("endDate"),
                url=EVENT_URL.format(slug=event.get("slug") or ""),
                outcome=str(outcomes[0]) if outcomes else None)


def parse_events(raw: Any, topic: Topic) -> list[dict]:
    """The items of the open events matching the topic; ValueError on a bad answer."""
    events = raw.get("events") if isinstance(raw, dict) else raw
    if events is None and isinstance(raw, dict):
        events = []  # a search with no result
    if not isinstance(events, list):
        raise ValueError("no events list")  # noqa: TRY004 - a bad answer, like a bad value
    inc = re.compile(topic.include, re.IGNORECASE)
    exc = re.compile(topic.exclude, re.IGNORECASE) if topic.exclude else None
    out = []
    for e in events:
        if not isinstance(e, dict) or e.get("closed") is True or e.get("active") is False:
            continue
        title = str(e.get("title") or "")
        if not inc.search(title) or (exc and exc.search(title)):
            continue
        for m in e.get("markets") or []:
            it = market_item(e, m)
            if it is not None:
                out.append(it)
    return out


@register
class Polymarket(DataSource):
    name = "polymarket"
    label = "Polymarket"
    description = ("Mercati di previsione Polymarket: probabilità implicite dai prezzi su Fed, "
                   "inflazione, lavoro, recessione, PIL e mercati; solo lettura dell'API "
                   "pubblica, poche richieste, mai ordini. Il sito è oscurato in Italia (ADM, "
                   "dal 27/07/2026) e i suoi termini vietano il trading dall'Italia: accettato "
                   "da Matteo, si spegne qui in ogni momento")
    capabilities = frozenset({"mercati di previsione"})
    default_rate_limit_per_min = 20  # a topic is at most two requests, cached 15 minutes
    attribution = ATTRIBUTION

    async def _read(self, topic: Topic) -> list[dict]:
        # the tags and searches of the topic read together (cold ≈ the slowest request)
        reads = [("tag", t) for t in topic.tags] + [("search", q) for q in topic.searches]

        async def one(r: tuple[str, str]) -> Any:
            kind, v = r
            if kind == "tag":
                return await self._json(EVENTS_URL, params={
                    "tag_slug": v, "active": "true", "closed": "false",
                    "order": "volume24hr", "ascending": "false", "limit": EVENTS_PER_READ})
            return await self._json(SEARCH_URL, params={
                "q": v, "events_status": "active", "limit_per_type": EVENTS_PER_READ})

        results = await gather_limited(reads, one)
        first_error(results)
        out: list[dict] = []
        for (kind, v), raw in zip(reads, results, strict=True):
            try:
                out += parse_events(raw, topic)
            except ValueError:
                raise self.unexpected(f"eventi {v}" if kind == "tag" else "ricerca") from None
        seen: set[tuple[str, str]] = set()
        unique = []
        for it in out:  # an event can come from a tag and a search
            key = (it["url"], it["question"])
            if key not in seen:
                seen.add(key)
                unique.append(it)
        return unique

    async def markets(self, topic: str, limit: int) -> dict:
        """The topic's markets by 24h volume (at most `limit`)."""
        items = await cache_json(self.redis, f"ds:polymarket:{topic}", CACHE_TTL_S,
                                 lambda: self._read(TOPICS_QUERIES[topic]))
        storico_dati.keep_predictions(self.name, topic, items)  # the «storico dei dati», never raises
        return {"markets": rank(items, limit), "attribution": ATTRIBUTION}

    async def health_check(self) -> None:
        await self._read(Topic(tags=("fed-rates",), include=r"."))
