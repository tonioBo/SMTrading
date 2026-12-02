"""The prediction markets of `get_predictions` (owner decision of 02/12/2026): Kalshi's
public market data and Polymarket's Gamma API, parsed on trimmed copies of the real answers
of 02/12/2026; the implied probability, the topic filters, the ranking and the caches."""

from decimal import Decimal

import httpx
import pytest
from ds_fakes import MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import kalshi, polymarket
from smtrading.datasources.base import DATA_SOURCES, SourceError
from smtrading.datasources.predictions import TOPICS, implied, rank


def test_registered_and_topics():
    assert DATA_SOURCES["kalshi"] is kalshi.Kalshi
    assert DATA_SOURCES["polymarket"] is polymarket.Polymarket
    for cls in (kalshi.Kalshi, polymarket.Polymarket):
        assert cls.label and cls.description and cls.capabilities and cls.attribution
        assert not cls.requires_key
    # every topic is mapped on both sources, nothing else
    assert set(kalshi.TOPICS_SERIES) == set(TOPICS) == set(polymarket.TOPICS_QUERIES)
    assert set(TOPICS) == {"fed", "inflazione", "lavoro", "recessione", "crescita", "mercati"}
    # the descriptions tell the owner why one is off and the other can be switched off
    assert "spenta" in kalshi.Kalshi.description and "Matteo" in kalshi.Kalshi.description
    assert "Italia" in polymarket.Polymarket.description
    assert "spegne" in polymarket.Polymarket.description


@pytest.mark.parametrize(("bid", "ask", "last", "want"), [
    ("0.93", "0.94", "0.93", (Decimal("0.935"), "mid")),
    ("0.03", "0.17", "0.18", (Decimal("0.18"), "last")),  # wide spread: the last trade
    ("0.03", "0.17", None, (Decimal("0.10"), "mid")),  # wide, no trade: the mid anyway
    ("0", "0.01", "0.01", (Decimal("0.005"), "mid")),
    (None, None, "0.4", (Decimal("0.4"), "last")),
    (None, None, None, (None, None)),
    ("0.5", "0.4", None, (None, None)),  # crossed book, no trade
])
def test_implied(bid, ask, last, want):
    d = lambda v: Decimal(v) if v is not None else None
    assert implied(d(bid), d(ask), d(last)) == want


def test_rank_caps_one_event():
    items = [{"event": "A", "volume_24h": 100 - i} for i in range(8)]
    items += [{"event": "B", "volume_24h": 1}]
    out = rank(items, 15)
    assert [x["event"] for x in out] == ["A"] * 5 + ["B"]
    assert len(rank(items, 3)) == 3


# ---- Kalshi ------------------------------------------------------------------------------

def test_kalshi_parse():
    raw = fixture_json("kalshi_events_KXFEDDECISION.json")
    items = kalshi.parse_events(raw, 2)
    assert len(items) == 10  # the two soonest meetings, five outcomes each
    hike = next(x for x in items if x["question"].startswith(
        "Will the Federal Reserve Hike rates by 25bps at their December 2026"))
    assert hike == {
        "question": "Will the Federal Reserve Hike rates by 25bps at their December 2026 "
                    "meeting?",
        "source": "Kalshi", "event": "Fed decision in Dec 2026?", "probability_pct": "93.5",
        "price_basis": "mid", "volume_24h": 429144, "volume_unit": "contratti",
        "close_date": "2026-12-09", "url": "https://kalshi.com/markets/kxfeddecision"}
    assert {x["event"] for x in items} == {"Fed decision in Dec 2026?",
                                           "Fed decision in Jan 2027?"}
    with pytest.raises(ValueError):
        kalshi.parse_events({"error": "x"}, 1)


def test_kalshi_legacy_cents_and_markdown():
    raw = {"events": [{"event_ticker": "KXGDP-X", "series_ticker": "KXGDP", "title": "GDP?",
                       "strike_date": "2027-01-28T13:30:00Z",
                       "markets": [{"title": "Will **real GDP** grow?", "status": "active",
                                    "yes_bid": 40, "yes_ask": 46, "last_price": 45,
                                    "volume_24h": 12, "close_time": "2027-01-28T13:29:00Z"},
                                   {"title": "settled", "status": "settled", "yes_bid": 1,
                                    "yes_ask": 2}]}]}
    (it,) = kalshi.parse_events(raw, 1)
    assert it["question"] == "Will real GDP grow?"
    assert it["probability_pct"] == "43.0" and it["volume_24h"] == 12


def _kalshi_routes():
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.params["series_ticker"] == "KXFEDDECISION":
            return httpx.Response(200, text=fixture_text("kalshi_events_KXFEDDECISION.json"))
        return httpx.Response(200, json={"events": [], "cursor": ""})
    return Recorder({kalshi.EVENTS_URL: answer})


async def test_kalshi_markets_and_cache():
    rec = _kalshi_routes()
    redis = MemRedis()
    src = kalshi.Kalshi({}, rec.client(), redis)
    out = await src.markets("fed", 15)
    assert out["attribution"] == kalshi.ATTRIBUTION and "Kalshi" in out["attribution"]
    ms = out["markets"]
    assert len(ms) == 10 and ms[0]["volume_24h"] == 1402551  # by volume
    assert ms[0]["probability_pct"] == "5.5"
    assert [r.url.params["series_ticker"] for r in rec.requests] == [
        "KXFEDDECISION", "KXFED", "KXRATECUTCOUNT"]
    assert all(r.url.params["status"] == "open"
               and r.url.params["with_nested_markets"] == "true" for r in rec.requests)
    await src.markets("fed", 3)
    assert len(rec.requests) == 3  # cached
    assert redis.ttl["ds:kalshi:fed"] >= 15 * 60


async def test_kalshi_errors():
    busy = Recorder({kalshi.EVENTS_URL: (429, "too many")})
    src = kalshi.Kalshi({}, busy.client(), None)
    with pytest.raises(SourceError):
        await src.markets("recessione", 15)
    assert src.outcome == (False, "HTTP 429")
    odd = Recorder({kalshi.EVENTS_URL: (200, {"message": "?"})})
    with pytest.raises(SourceError, match="formato inatteso"):
        await kalshi.Kalshi({}, odd.client(), None).markets("recessione", 15)


# ---- Polymarket --------------------------------------------------------------------------

def test_polymarket_parse_tag():
    raw = fixture_json("polymarket_events_fed-rates.json")
    items = polymarket.parse_events(raw, polymarket.TOPICS_QUERIES["fed"])
    assert len(items) == 24
    top = max(items, key=lambda x: x["volume_24h"])
    assert top == {
        "question": "Will the Fed increase interest rates by 25 bps after the December 2026 "
                    "meeting?",
        "source": "Polymarket", "event": "Fed Decision in December?",
        "probability_pct": "93.6", "price_basis": "mid", "volume_24h": 1951303,
        "volume_unit": "USD", "close_date": "2026-12-09",
        "url": "https://polymarket.com/event/fed-decision-in-december-20260729232808632"}
    two = next(x for x in items if x["question"] == "Will 2 Fed rate cuts happen in 2026?")
    assert two["probability_pct"] == "0.1" and two["volume_24h"] == 2355  # no bid: 0
    five = next(x for x in items if x["question"] == "Will 5 Fed rate cuts happen in 2026?")
    assert five["volume_24h"] == 0


def test_polymarket_parse_search_filters_countries_and_closed():
    raw = fixture_json("polymarket_search_recession.json")
    items = polymarket.parse_events(raw, polymarket.TOPICS_QUERIES["recessione"])
    assert [x["event"] for x in items] == ["US recession by end of 2026?",
                                           "US recession by end of 2027?",
                                           "Dem sweep & US recession by end of 2027?",
                                           "Dem sweep & US recession by end of 2027?"]
    assert items[0]["probability_pct"] == "1.6"
    assert polymarket.parse_events({"events": None}, polymarket.TOPICS_QUERIES["fed"]) == []
    with pytest.raises(ValueError):
        polymarket.parse_events("x", polymarket.TOPICS_QUERIES["fed"])


def test_polymarket_other_outcome_named():
    e = {"title": "Bitcoin vs. Gold vs. S&P 500 in 2026", "slug": "b",
         "markets": [{"question": "Up?", "outcomes": "[\"Up\", \"Down\"]",
                      "outcomePrices": "[\"0.6\", \"0.4\"]", "volume24hr": 5}]}
    (it,) = polymarket.parse_events([e], polymarket.TOPICS_QUERIES["mercati"])
    assert it["outcome"] == "Up" and it["probability_pct"] == "60.0"
    assert it["price_basis"] == "last"


async def test_polymarket_markets_reads_tags_and_searches_once():
    def search(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=fixture_text("polymarket_search_recession.json"))
    rec = Recorder({polymarket.EVENTS_URL: (200, fixture_text(
        "polymarket_events_fed-rates.json")), polymarket.SEARCH_URL: search})
    redis = MemRedis()
    src = polymarket.Polymarket({}, rec.client(), redis)
    out = await src.markets("recessione", 15)
    assert len(out["markets"]) == 4 and out["attribution"] == polymarket.ATTRIBUTION
    (req,) = rec.requests
    assert str(req.url).startswith(polymarket.SEARCH_URL)
    assert req.url.params["q"] == "recession" and req.url.params["events_status"] == "active"
    out = await src.markets("fed", 15)
    assert len(rec.requests) == 2
    tag = rec.requests[1].url.params
    assert tag["tag_slug"] == "fed-rates" and tag["closed"] == "false"
    assert tag["order"] == "volume24hr"
    assert len(out["markets"]) == 15
    assert max(sum(1 for m in out["markets"] if m["event"] == ev)
               for ev in {m["event"] for m in out["markets"]}) <= 5
    await src.markets("fed", 15)
    assert len(rec.requests) == 2  # cached


async def test_polymarket_dedupes_tag_and_search():
    page = fixture_text("polymarket_events_fed-rates.json")
    rec = Recorder({polymarket.EVENTS_URL: (200, page),
                    polymarket.SEARCH_URL: (200, '{"events": ' + page + "}")})
    src = polymarket.Polymarket({}, rec.client(), None)
    items = await src._read(polymarket.Topic(tags=("fed-rates",), searches=("fed",),
                                             include=r"fed"))
    assert len(items) == 24


async def test_polymarket_down():
    rec = Recorder({polymarket.EVENTS_URL: (503, "busy")})
    src = polymarket.Polymarket({}, rec.client(), None)
    with pytest.raises(SourceError, match="Polymarket"):
        await src.markets("fed", 15)
    assert src.outcome == (False, "HTTP 503")
