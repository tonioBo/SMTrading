"""The read-only tools of the five pieces of information (16/12) through the MCP server: get_central_banks,
get_insider_trades, get_company_links read back SMTrading's database; nothing read answers empty lists; bad
arguments are INVALID_ORDER; get_news shows an unconfirmed rumour."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.informazioni.models import (
    Legame,
    LetturaLegami,
    NotaBanca,
    OperazioneInsider,
    VoceNotizia,
)
from smtrading.newsllm.models import NewsClassification
from smtrading.storico.dati_models import NewsRow


async def _seed(db_url, rows) -> None:
    engine = make_engine(db_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        for r in rows:
            s.add(r)
            await s.flush()
        await s.commit()
    await engine.dispose()


async def test_central_banks(mcp_server, mcp_call):
    now = datetime.now(UTC)
    await _seed(mcp_server.db_url, [
        NotaBanca(banca="fed", tipo="comunicato", titolo="FOMC statement", link="https://fed.test/1",
                  pubblicato_at=now - timedelta(days=1), esito="ok", tono="falco", decisione="invariati",
                  cosa_cambia="Tassi fermi.", novita="Più restrittiva."),
        NotaBanca(banca="bce", tipo="discorso", titolo="Lane speech", link="https://ecb.test/1",
                  pubblicato_at=now - timedelta(days=2), esito="ok", tono="neutro", cosa_cambia="Nulla."),
        NotaBanca(banca="bce", tipo="discorso", titolo="unread", link="https://ecb.test/2",
                  pubblicato_at=now - timedelta(hours=1)),
        NotaBanca(banca="fed", tipo="discorso", titolo="old", link="https://fed.test/0",
                  pubblicato_at=now - timedelta(days=40), esito="ok", tono="colomba", cosa_cambia="x")])
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_central_banks", {})
    assert not err, out
    assert [d["titolo"] for d in out["documenti"]] == ["FOMC statement", "Lane speech"]
    assert out["documenti"][0]["decisione"] == "invariati" and "decisione" not in out["documenti"][1]
    assert out["troncato"] is False and out["totale"] == 2
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_central_banks", {"bank": "ECB", "days": "3"})
    assert not err and [d["banca"] for d in out["documenti"]] == ["bce"]
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_central_banks", {"bank": "boj"})
    assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == "bank"


async def test_insider_trades(mcp_server, mcp_call):
    today = datetime.now(UTC).date()
    common = {"persona": "Rossi Mario", "ruolo": "CEO", "link": "https://sec.test/f.xml", "depositato": today}
    await _seed(mcp_server.db_url, [
        OperazioneInsider(chiave="a:0", simbolo="AAPL", data=today - timedelta(days=3), codice="P", acquisito=True,
                          azioni=D(1000), prezzo=D("10.5"), **common),
        OperazioneInsider(chiave="a:1", simbolo="AAPL", data=today - timedelta(days=2), codice="S", acquisito=False,
                          azioni=D(100), prezzo=D(20), piano_10b5_1=True, **common),
        OperazioneInsider(chiave="a:2", simbolo="AAPL", data=today - timedelta(days=200), codice="S",
                          acquisito=False, azioni=D(5), prezzo=D(1), **common)])
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_insider_trades", {"symbol": "aapl"})
    assert not err, out
    assert [o["codice"] for o in out["operazioni"]] == ["S", "P"]
    assert out["riepilogo"] == {
        "acquisti_mercato": {"operazioni": 1, "azioni": "1000", "valore_usd": "10500"},
        "vendite_piano_10b5_1": {"operazioni": 1, "azioni": "100", "valore_usd": "2000"}}
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_insider_trades", {"symbol": "MSFT"})
    assert not err and out["operazioni"] == [] and out["riepilogo"] == {}
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_insider_trades", {"symbol": "AAPL", "days": 0})
    assert err and out["code"] == "INVALID_ORDER"


async def test_company_links_and_rumour_in_the_news(mcp_server, mcp_call):
    now = datetime.now(UTC)
    news = NewsRow(link_key=uuid.uuid4().hex, title_key=uuid.uuid4().hex, title="TSMC faces export probe",
                   provider="finnhub", published_at=now - timedelta(hours=2), link="https://n.test/1")
    rumour = NewsRow(link_key=uuid.uuid4().hex, title_key=uuid.uuid4().hex, provider="finnhub",
                     title="Apple reportedly in talks to buy a studio", published_at=now - timedelta(hours=1),
                     link="https://n.test/2", symbols=["AAPL"])
    await _seed(mcp_server.db_url, [
        Legame(simbolo="AAPL", relazione="fornitore", nome="Taiwan Semiconductor Manufacturing Company",
               legato="TSM", documento="https://sec.test/10k", data_documento=date(2026, 10, 31)),
        LetturaLegami(simbolo="AAPL", documento="https://sec.test/10k", esito="ok", nomi=1),
        news, rumour])
    await _seed(mcp_server.db_url, [
        NewsClassification(news_id=news.id, version="v", model="m", esito="ok", corrente=True, tipo="legale_regolatorio",
                           simbolo="TSM", grave_modello=True, classified_at=now - timedelta(hours=2)),
        NewsClassification(news_id=rumour.id, version="v", model="m", esito="ok", corrente=True,
                           tipo="acquisizione_fusione", simbolo="AAPL", classified_at=now - timedelta(hours=1)),
        VoceNotizia(news_id=rumour.id, esito="ok", non_confermata=True, motivo="fonti anonime")])
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_company_links", {"symbol": "aapl"})
    assert not err, out
    assert out["dal_bilancio"]["fornitori"] == [{"nome": "Taiwan Semiconductor Manufacturing Company",
                                                 "ticker": "TSM"}]
    assert out["dal_bilancio"]["esito"] == "ok"
    g = out["notizie_gravi_legati"]
    assert len(g) == 1 and g[0]["legato"] == "TSM" and g[0]["notizia"]["headline"] == "TSMC faces export probe"
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_company_links", {"symbol": "ZZZZ"})
    assert not err and out["dal_bilancio"]["esito"] == "non ancora letto" and out["notizie_gravi_legati"] == []
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_history", {"symbol": "AAPL"})
    assert not err, out
    item = next(i for i in out["items"] if i["title"].startswith("Apple reportedly"))
    assert item["classificazione"]["non_confermata"] is True
    assert item["classificazione"]["motivo_voce"] == "fonti anonime"
