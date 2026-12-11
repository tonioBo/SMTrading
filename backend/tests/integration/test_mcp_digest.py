"""get_digest (uso 4, spec 2026-12-11-riassunti-agenti): the agents read the local model's digests from Redis, read
only; symbols without one are `mancanti`; every answer adds to the served counts (the saving we can show)."""

from datetime import UTC, datetime
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Decision
from smtrading.common.db import make_engine
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import riassunti
from smtrading.positions.models import Position
from smtrading.watch.models import Watchlist, WatchlistItem


def digest(sym: str, finestra: str = "giorno") -> dict:
    return {"simbolo": sym, "finestra": finestra, "data": "2026-12-11", "generato_at": "2026-12-11T06:30:00+00:00",
            "modello": "qwen3-14b", "impronta": "abc", "testo": "Eni porta il riacquisto a 1.500 milioni.",
            "punti": [], "tono": "positivo", "gravi": [], "conteggi": {"notizie": 3, "gravi": 0},
            "mercato": {}, "eventi": [], "misura": {"caratteri_prima": 4000, "caratteri_dopo": 800}}


async def test_get_digest_reads_counts_and_lists_missing(mcp_server, mcp_call, redis_url):
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    try:
        await riassunti.store(redis, digest("ENI.MI"))
        await riassunti.store(redis, digest("ENI.MI", "intraday"))
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_digest",
                                  {"symbols": ["eni.mi", "AAPL"]})
        assert not err, out
        assert out["finestra"] == "giorno" and out["mancanti"] == ["AAPL"] and out["stato"] == "spento"
        [d] = out["riassunti"]
        assert d["simbolo"] == "ENI.MI" and d["testo"].startswith("Eni") and "impronta" not in d
        assert "get_news" in out["nota"]
        served = (await riassunti.served(redis, datetime.now(UTC), days=1))[0]
        assert served["chiamate"] == 1 and served["riassunti"] == 1 and served["caratteri_prima"] == 4000
        assert served["risparmio_pct"] == 80.0

        # default: held in the agent's portfolios, then their open proposals, then the agent's watchlists
        engine = make_engine(mcp_server.db_url)
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            s.add(Instrument(symbol="ENI.MI", name="Eni", asset_class=AssetClass.eu_equity, market="MIL",
                             currency="EUR"))
            await s.flush()
            s.add(Position(portfolio_id=mcp_server.demo_id, symbol="ENI.MI", qty=Decimal(10),
                           avg_price=Decimal(13)))
            wl = Watchlist(agent_id=mcp_server.agent_id, name="osservati")
            s.add(wl)
            await s.flush()
            s.add(WatchlistItem(watchlist_id=wl.id, symbol="AAPL"))
            s.add(Decision(agent_id=mcp_server.agent_id, portfolio_id=mcp_server.demo_id, kind="proposal",
                           summary="x", symbols=["UCG.MI"], details={"ref": "PROP-1"}))
            await s.commit()
        await engine.dispose()
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_digest", {"finestra": "intraday"})
        assert not err, out
        assert [d["simbolo"] for d in out["riassunti"]] == ["ENI.MI"] and out["mancanti"] == ["UCG.MI", "AAPL"]
        assert out["riassunti"][0]["finestra"] == "intraday"

        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_digest", {"finestra": "settimana"})
        assert err
    finally:
        await redis.flushdb()
        await redis.aclose()
