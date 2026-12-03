"""Run inside the worker container: read-only provider checks for the catalog build.

Input /tmp/cat/candidates.json (host parse), output /tmp/cat/verified.json.
- Alpaca: GET /v2/assets (the paper broker link, one call), then daily bars of the last ~30 days for many
  symbols per request (the `alpaca` market data connector), through the shared rate limiter and quota.
- Yahoo: v7 quote in chunks of 50 through PortalYahoo (the `yahoo` bucket and quota, portal pause on 429).
- Crypto: Binance exchangeInfo + 24h tickers, Kraken AssetPairs + Ticker, CoinGecko coins/markets (a few calls).
Never prints keys.
"""
import asyncio
import json
import statistics
import sys
from datetime import UTC, datetime, timedelta

import httpx
from redis.asyncio import Redis
from sqlalchemy import select

from smtrading.brokers.models import BrokerLink
from smtrading.brokers.service import open_adapter
from smtrading.common.config import get_settings
from smtrading.common.db import get_sessionmaker
from smtrading.connectors.service import get_connector_config
from smtrading.marketdata.providers.alpaca import AlpacaProvider
from smtrading.marketdata.ratelimit import acquire
from smtrading.marketdata import quota
from smtrading.marketsportal.yahoo import PortalYahoo

IN, OUT = "/tmp/cat/candidates.json", "/tmp/cat/verified.json"
FIELDS = ["symbol", "longName", "shortName", "currency", "exchange", "fullExchangeName", "quoteType",
          "regularMarketPrice", "averageDailyVolume3Month", "averageDailyVolume10Day", "marketState"]


async def alpaca_assets(sm, http) -> list[dict]:
    async with sm() as s:
        links = (await s.scalars(select(BrokerLink).where(BrokerLink.kind == "alpaca_paper",
                                                           BrokerLink.enabled.is_(True)))).all()
    if not links:
        raise SystemExit("no enabled alpaca_paper link")
    async with sm() as s, open_adapter(s, links[0].id, http, sessionmaker=sm) as ad:
        await s.rollback()
        resp = await ad._request("GET", "/v2/assets", params={"status": "active", "asset_class": "us_equity"})
        resp.raise_for_status()
        return resp.json()


async def alpaca_bars(sm, redis, http, symbols: list[str]) -> dict[str, list[dict]]:
    async with sm() as s:
        cfg = await get_connector_config(s, "alpaca")
    p = AlpacaProvider(cfg, http)
    end = datetime.now(UTC) - timedelta(hours=1)
    start = end - timedelta(days=32)
    out: dict[str, list[dict]] = {}
    for i in range(0, len(symbols), 200):
        chunk = symbols[i:i + 200]
        params = {"symbols": ",".join(chunk), "timeframe": "1Day", "start": start.isoformat().replace("+00:00", "Z"),
                  "end": end.isoformat().replace("+00:00", "Z"), "limit": 10000, "feed": "sip",
                  "adjustment": "raw"}
        while True:
            while not await acquire(redis, "alpaca", 200):
                await asyncio.sleep(1)
            await quota.count(redis, "alpaca", 1)
            data = await p._get("/v2/stocks/bars", params)
            for sym, rows in (data.get("bars") or {}).items():
                out.setdefault(sym, []).extend({"c": float(r["c"]), "v": float(r["v"])} for r in rows)
            tok = data.get("next_page_token")
            if not tok:
                break
            params = {**params, "page_token": tok}
        await asyncio.sleep(0.5)
        print("bars", i + len(chunk), "/", len(symbols), flush=True)
    return out


async def yahoo_quotes(yahoo: PortalYahoo, symbols: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(symbols), 50):
        chunk = symbols[i:i + 50]
        for attempt in range(6):
            try:
                rows, failed = await yahoo.quotes_detailed(chunk, FIELDS)
                out.update(rows)
                break
            except Exception as e:  # noqa: BLE001
                print("yahoo wait:", type(e).__name__, str(e)[:120], flush=True)
                await asyncio.sleep(20 * (attempt + 1))
        await asyncio.sleep(2.0)  # gentle: ~25 requests a minute at most
        if i % 500 == 0:
            print("yahoo", i + len(chunk), "/", len(symbols), flush=True)
    return out


async def crypto(http) -> dict:
    out = {}
    r = await http.get("https://api.binance.com/api/v3/exchangeInfo", params={"permissions": "SPOT"})
    out["binance_info"] = [{"symbol": s["symbol"], "base": s["baseAsset"], "quote": s["quoteAsset"],
                            "status": s["status"]} for s in r.json()["symbols"] if s["quoteAsset"] == "USDT"]
    r = await http.get("https://api.binance.com/api/v3/ticker/24hr")
    out["binance_24h"] = {t["symbol"]: {"last": t["lastPrice"], "qv": t["quoteVolume"]} for t in r.json()
                          if t["symbol"].endswith("USDT")}
    r = await http.get("https://api.kraken.com/0/public/AssetPairs")
    pairs = {k: v for k, v in r.json()["result"].items() if v.get("quote") in ("ZUSD", "USD")}
    out["kraken_pairs"] = {k: {"altname": v["altname"], "wsname": v.get("wsname"), "status": v.get("status")}
                           for k, v in pairs.items()}
    r = await http.get("https://api.kraken.com/0/public/Ticker")
    out["kraken_ticker"] = {k: {"last": v["c"][0], "vol": v["v"][1], "vwap": v["p"][1]}
                            for k, v in r.json()["result"].items() if k in pairs}
    cg = []
    for page in (1, 2, 3):
        r = await http.get("https://api.coingecko.com/api/v3/coins/markets",
                           params={"vs_currency": "usd", "order": "market_cap_desc", "per_page": 250, "page": page})
        if r.status_code != 200:
            print("coingecko", r.status_code)
            break
        cg += [{"id": c["id"], "symbol": c["symbol"], "name": c["name"], "price": c["current_price"],
                "vol": c["total_volume"], "rank": c["market_cap_rank"]} for c in r.json()]
        await asyncio.sleep(3)
    out["coingecko"] = cg
    return out


async def main() -> None:
    cand = json.load(open(IN))
    settings = get_settings()
    sm = get_sessionmaker()
    redis = Redis.from_url(settings.redis_url)
    res: dict = {}
    async with httpx.AsyncClient(timeout=30) as http:
        step = sys.argv[1] if len(sys.argv) > 1 else "all"
        if step in ("all", "us"):
            assets = await alpaca_assets(sm, http)
            keep = [a for a in assets if a.get("tradable") and a.get("status") == "active"
                    and a.get("exchange") in ("NYSE", "NASDAQ", "ARCA", "AMEX", "BATS")]
            print("alpaca assets", len(assets), "tradable on main exchanges", len(keep), flush=True)
            res["alpaca"] = keep
            bars = await alpaca_bars(sm, redis, http, [a["symbol"] for a in keep])
            stats = {}
            for sym, rows in bars.items():
                rows = rows[-20:]
                if not rows:
                    continue
                stats[sym] = {"last": rows[-1]["c"], "n": len(rows),
                              "mdv": statistics.median(r["c"] * r["v"] for r in rows)}
            res["us_stats"] = stats
            json.dump(res, open(OUT + ".us", "w"))
        if step in ("all", "yahoo"):
            prev = json.load(open(OUT + ".us"))
            res.update(prev)
            us_ok = [s for s, v in prev["us_stats"].items() if v["last"] >= 5 and v["mdv"] >= 10_000_000 and v["n"] >= 10]
            us_y = [s.replace(".", "-") for s in us_ok]
            eu_y = list(cand["eu"]) + [e["ysym"] for e in cand["etf"] if e["turnover_meur"] >= 10]
            yahoo = PortalYahoo(redis, sm)
            fx = await yahoo_quotes(yahoo, ["EURUSD=X", "EURCHF=X", "EURSEK=X", "EURDKK=X", "EURNOK=X"])
            res["fx"] = {k: v.get("regularMarketPrice") for k, v in fx.items()}
            res["yahoo"] = await yahoo_quotes(yahoo, sorted(set(us_y + eu_y)))
            json.dump(res, open(OUT + ".yahoo", "w"))
        if step in ("all", "crypto"):
            res["crypto"] = await crypto(http)
            json.dump(res["crypto"], open(OUT + ".crypto", "w"))
        if step == "crypto_yahoo":
            syms = json.load(open(IN.replace("candidates", "crypto_syms")))
            yahoo = PortalYahoo(redis, sm)
            json.dump(await yahoo_quotes(yahoo, syms), open(OUT + ".crypto_yahoo", "w"))
    await redis.aclose()


asyncio.run(main())
