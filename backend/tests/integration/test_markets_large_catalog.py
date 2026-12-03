"""The Markets page with a large catalog (5,000 instruments): the list filtered, sorted and
paged on the server with each row's figures at the last close (database only), the
facets, the sector map of the whole catalog from the daily rows, the most traded, the
screener in SQL — and no provider call for any of it."""

import time
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import insert, select
from test_admin_markets_explore import admin  # noqa: F401  (the fixture)

D = Decimal
TARGET = 5000


async def _seed_large(admin) -> list[str]:  # noqa: F811
    """Simulated instruments up to TARGET (a third EU, the rest US), each with a daily row
    whose turnover and changes follow its number; the seed's own instruments get rows too,
    except AAPL (no row yet: it sorts last)."""
    from smtrading.instruments.models import AssetClass, Instrument
    from smtrading.marketsportal.models import MarketScreenRow

    async with admin.sm() as s:
        have = list(await s.scalars(select(Instrument.symbol)))
        rows = []
        for n in range(TARGET - len(have)):
            eu = n % 3 == 0
            rows.append({
                "symbol": f"SIM{n:05d}" + (".DE" if eu else ""), "name": f"Simulated {n} Corp",
                "asset_class": AssetClass.eu_equity if eu else AssetClass.us_equity,
                "market": "XETRA" if eu else "NYSE", "currency": "EUR" if eu else "USD",
                "lot_size": D(1), "tick_size": D("0.01"), "shortable": False, "active": True,
                "provider_symbols": {}, "sector": "Finanza" if n % 2 else "Industria",
                "industry": "Sim", "indices": []})
        await s.execute(insert(Instrument), rows)
        syms = [sym for sym in have if sym != "AAPL"] + [r["symbol"] for r in rows]
        now = datetime.now(UTC)
        await s.execute(insert(MarketScreenRow), [{
            "symbol": sym, "as_of": date(2026, 12, 1), "computed_at": now, "bars": 300,
            "close": D(10 + k % 90), "rsi14": D(20 + k % 60), "sma200": D(50), "high_52w": D(200),
            "low_52w": D(5), "day_high": D(100), "day_low": D(9), "volume": D(1000 * (k % 500 + 1)),
            "avg_volume20": D(0) if k == 1 else D(2000 * (k % 4000 + 1)),
            "chg_1d": D(k % 1000 - 500) / 100, "chg_1w": D(k % 30), "chg_1m": D(1), "chg_ytd": D(k % 77)}
            for k, sym in enumerate(syms)])
        await s.commit()
    return syms


@pytest.fixture
async def large(admin):  # noqa: F811
    calls: list[tuple] = []
    qs = admin.qs
    for name in ("get_quotes", "get_day_changes", "get_bars"):
        orig = getattr(qs, name)

        async def spy(*a, _orig=orig, _name=name, **kw):
            calls.append((_name, a))
            return await _orig(*a, **kw)

        setattr(qs, name, spy)
    admin.syms = await _seed_large(admin)
    admin.calls = calls
    return admin


async def _list(client_ns, **params):
    r = await client_ns.client.get("/api/instruments", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_list_pages_filters_sorts_the_large_catalog_without_providers(large):
    t = time.perf_counter()
    page = await _list(large, limit=50)
    assert page["total"] == TARGET and len(page["items"]) == 50
    first = page["items"][0]
    assert set(first["metrics"]) == {"as_of", "close", "chg_1d", "chg_1w", "chg_1m", "chg_ytd",
                                     "volume", "turnover", "liquidity"}
    # by liquidity, highest first; no row (AAPL) and no volume (k == 1) last
    liq = await _list(large, sort="liquidity", dir="desc", limit=500)
    values = [D(i["metrics"]["turnover"]) for i in liq["items"]]
    assert values == sorted(values, reverse=True)
    last = await _list(large, sort="liquidity", dir="desc", offset=TARGET - 2, limit=50)
    assert {i["symbol"] for i in last["items"]} == {"AAPL", large.syms[1]}
    assert [i["metrics"] is None for i in last["items"]].count(True) == 1
    # the day change and the period changes are server sorts across every page
    up = await _list(large, sort="change", dir="desc", limit=5)
    assert D(up["items"][0]["metrics"]["chg_1d"]) == D("4.99")
    down = await _list(large, sort="change", dir="asc", limit=5)
    assert D(down["items"][0]["metrics"]["chg_1d"]) == -5
    ytd = await _list(large, sort="chg_ytd", dir="desc", offset=100, limit=50)
    assert all(D(i["metrics"]["chg_ytd"]) <= 76 for i in ytd["items"])
    # filters: country (from the market), currency, liquidity band, together with a search
    de = await _list(large, country="DE", limit=5)
    from sqlalchemy import func

    from smtrading.instruments.models import Instrument
    async with large.sm() as s:  # the seed catalog's XETRA titles plus the simulated ones
        xetra = await s.scalar(select(func.count()).select_from(Instrument).where(
            Instrument.market == "XETRA", Instrument.active.is_(True)))
    assert de["total"] == xetra > 0 and all(i["market"] == "XETRA" for i in de["items"])
    eur = await _list(large, currency="eur", asset_class="eu_equity", limit=5)
    assert eur["total"] >= de["total"] and all(i["currency"] == "EUR" for i in eur["items"])
    high = await _list(large, liquidity="high", limit=500)
    assert high["total"] > 0 and all(i["metrics"]["liquidity"] == "high" for i in high["items"])
    assert all(D(i["metrics"]["turnover"]) >= 100_000_000 for i in high["items"])
    none = await _list(large, liquidity="none")
    assert none["total"] == 2  # AAPL (no row) and the row without volume
    hit = await _list(large, query="simulated 4", country="US", sort="liquidity", dir="desc")
    assert hit["total"] > 0 and all("Simulated 4" in i["name"] for i in hit["items"])
    assert all(i["market"] == "NYSE" for i in hit["items"])
    for bad in ({"country": "XX"}, {"liquidity": "huge"}, {"currency": "EURO"},
                {"sort": "price"}, {"quick": "hot"}):
        r = await large.client.get("/api/instruments", params=bad)
        assert r.status_code == 400, bad
    assert large.calls == []  # database only
    assert time.perf_counter() - t < 30


async def test_quick_filters_favorites_and_followed(large):
    from smtrading.marketdata.streaming import track

    assert (await _list(large, quick="favorites"))["total"] == 0
    r = await large.client.put("/api/markets/favorites/SIM00001")
    assert r.status_code == 200, r.text
    fav = await _list(large, quick="favorites")
    assert [i["symbol"] for i in fav["items"]] == ["SIM00001"]
    assert (await _list(large, quick="followed"))["total"] == 0
    await track(large.redis, ["SIM00002", "MSFT"], source="admin")
    followed = await _list(large, quick="followed", sort="symbol")
    assert [i["symbol"] for i in followed["items"]] == ["MSFT", "SIM00002"]


async def test_facets_count_every_filter(large):
    r = await large.client.get("/api/instruments/facets")
    assert r.status_code == 200, r.text
    f = r.json()
    assert f["total"] == TARGET
    assert sum(c["count"] for c in f["asset_classes"]) == TARGET
    markets = {m["code"]: m for m in f["markets"]}
    assert markets["XETRA"]["country"] == "DE" and markets["CRYPTO"]["country"] is None
    countries = {c["code"]: c for c in f["countries"]}
    assert countries["US"]["label"] == "Stati Uniti"
    assert countries["US"]["count"] == markets["NYSE"]["count"] + markets["NASDAQ"]["count"]
    assert {c["code"] for c in f["currencies"]} >= {"USD", "EUR"}
    bands = {b["code"]: b["count"] for b in f["liquidity"]}
    assert sum(bands.values()) == TARGET and bands["none"] == 2
    assert f["universes"][0] == {"code": "ALL", "label": "Tutto il catalogo"}


async def test_whole_catalog_map_from_the_daily_rows_and_most_traded(large):
    r = await large.client.get("/api/markets/snapshot", params={"universe": "ALL"})
    assert r.status_code == 200, r.text
    snap = r.json()
    assert snap["source"] == "closes" and snap["total"] == TARGET
    assert snap["covered"] == TARGET - 1  # AAPL has no row yet
    assert sum(t["count"] for t in snap["sectors"]) == snap["covered"]
    big = max(snap["sectors"], key=lambda t: t["count"])
    assert big["count"] > 60 and len(big["members"]) == 60  # best and worst only
    changes = [D(m["change_pct"]) for m in big["members"]]
    assert changes == sorted(changes, reverse=True)
    assert len(snap["gainers"]) == len(snap["losers"]) == 10
    assert len(snap["active"]) == 10
    traded = [D(a["traded"]) for a in snap["active"]]
    assert traded == sorted(traded, reverse=True)
    assert len(r.content) < 300_000  # a light answer for 5,000 instruments
    # the period maps of a universe come from the same rows
    r = await large.client.get("/api/markets/snapshot", params={"universe": "ALL", "period": "ytd"})
    assert r.json()["source"] == "closes"
    assert large.calls == []  # no provider call: the database only


async def test_small_universe_stays_live(large):
    large.qs.set_day_change("MSFT", D("410"), D("400"))
    snap = (await large.client.get("/api/markets/snapshot", params={"universe": "NDX"})).json()
    assert snap["source"] == "live"
    assert [c[0] for c in large.calls] == ["get_day_changes"]
    assert any(m["symbol"] == "MSFT" for t in snap["sectors"] for m in t["members"])
    active = {a["symbol"]: a for a in snap["active"]}
    if "MSFT" in active:  # the live change wins over the last close
        assert D(active["MSFT"]["change_pct"]) == D("2.5")


async def test_screener_in_sql_matches_the_presets(large):
    from smtrading.marketsportal.models import MarketScreenRow
    from smtrading.marketsportal.screener import PRESET_WHERE, PRESETS

    async with large.sm() as s:
        rows = list(await s.scalars(select(MarketScreenRow)))
        for code, (_, match) in PRESETS.items():
            sql = set(await s.scalars(select(MarketScreenRow.symbol).where(PRESET_WHERE[code])))
            assert sql == {r.symbol for r in rows if match(r)}, code
    r = await large.client.get("/api/markets/screener",
                               params={"preset": "rsi_oversold", "universe": "ALL", "limit": 100})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == TARGET and body["computed"] == TARGET - 1
    assert body["matched"] > 100 and len(body["items"]) == 100
    syms = [i["symbol"] for i in body["items"]]
    assert len(set(syms)) == 100 and all(D(i["rsi14"]) < 30 for i in body["items"])
    assert large.calls == []
