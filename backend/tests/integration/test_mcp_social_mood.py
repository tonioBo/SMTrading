"""get_social_mood (uso 9): a symbol's social mood read back from SMTrading's database through the MCP server —
days oldest first, signals, the newest non-spam excerpts without authors, the switched-on sources and the note;
nothing read yet answers empty lists, a bad symbol or days is INVALID_ORDER."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.umore.models import SocialPost


async def seed(db_url, symbol, rows) -> None:
    engine = make_engine(db_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        for i, (at, tono, spam) in enumerate(rows):
            s.add(SocialPost(fonte="social_bluesky", simbolo=symbol, impronta=f"h{i}", estratto=f"post {i}",
                             postato_at=at, letto_at=at, esito="ok", tono=tono, argomento="altro", voce=False, spam=spam))
        await s.commit()
    await engine.dispose()


async def test_mood_days_signals_and_excerpts(mcp_server, mcp_call):
    now = datetime.now(UTC).replace(microsecond=0)
    old = [(now - timedelta(days=d), 1, False) for d in range(2, 32)]
    today = [(now - timedelta(minutes=i + 1), -1, False) for i in range(12)] + [(now, 2, True)]
    await seed(mcp_server.db_url, "TSLA", old + today)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_social_mood", {"symbol": "tsla", "days": "3"})
    assert not err, out
    assert out["symbol"] == "TSLA" and len(out["giorni"]) == 3
    last = out["giorni"][-1]
    assert last["menzioni"] == 12 and last["spam"] == 1 and "picco_menzioni" in last["segnali"]
    assert "tono_crollato" in last["segnali"]
    assert last["storico_sufficiente"] is True and last["media_30g"] is not None
    assert len(out["ultimi_post"]) == 10 and all(p["estratto"].startswith("post ") for p in out["ultimi_post"])
    assert all("autore" not in p and "author" not in p for p in out["ultimi_post"])
    assert out["fonti_accese"] == [] and "mai un segnale d'ordine" in out["nota"]


async def test_nothing_read_and_bad_arguments(mcp_server, mcp_call):
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_social_mood", {"symbol": "AAPL"})
    assert not err, out
    assert len(out["giorni"]) == 7 and all(g["menzioni"] == 0 for g in out["giorni"]) and out["ultimi_post"] == []
    # never observed: no baseline to compare with, not «an average of 0»
    assert all(g["storico_sufficiente"] is False and g["media_30g"] is None for g in out["giorni"])
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_social_mood", {"symbol": "AAPL", "days": 99})
    assert err
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_social_mood", {"symbol": " "})
    assert err
