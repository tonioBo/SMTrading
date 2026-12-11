"""get_document_cards (uso 6): the cards the local model wrote, read only from the database, newest document first;
the error rows never shown; `since` and `limit` honoured; a bad symbol refused."""

from datetime import date

from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.documenti.models import DocumentCard
from smtrading.mcp.roles import ROLE_TOOLS


def row(chiave, data, *, esito="ok", simbolo="AAPL", impatto="positivo"):
    scheda = None if esito != "ok" else {
        "fatti_chiave": [{"testo": "Ricavi 1,234.5 milioni", "numeri": ["1,234.5"]}], "fatti_scartati": 0,
        "impatto": impatto, "motivo": "Ricavi in crescita",
        "segnali_allarme": [{"tipo": "diluizione", "fonte": "regola", "voce": "3.02"}]}
    return DocumentCard(simbolo=simbolo, fonte="sec_edgar", chiave=chiave, tipo="8-K", voci=["2.02"],
                        titolo="Current report", data=data, link=chiave, esito=esito,
                        impatto=impatto if esito == "ok" else None, scheda=scheda, modello="qwen3-14b",
                        versione="doc1|qwen3-14b", parti=1)


async def test_get_document_cards(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        s.add_all([row("https://sec.test/a", date(2026, 11, 5)), row("https://sec.test/b", date(2026, 12, 4)),
                   row("https://sec.test/c", date(2026, 12, 6), esito="errore"),
                   row("https://sec.test/d", date(2026, 12, 6), simbolo="MSFT")])
        await s.commit()
    await engine.dispose()

    async def call(args):
        return await mcp_call(mcp_server.url, mcp_server.token, "get_document_cards", args)

    err, out = await call({"symbol": "aapl"})
    assert not err, out
    assert out["symbol"] == "AAPL" and out["count"] == 2 and "verify" in out["note"]
    assert [c["data"] for c in out["cards"]] == ["2026-12-04", "2026-11-05"]
    c = out["cards"][0]
    assert c["fatti_chiave"] == [{"testo": "Ricavi 1,234.5 milioni", "numeri": ["1,234.5"]}]
    assert (c["impatto"], c["motivo"], c["tipo"], c["voci"]) == ("positivo", "Ricavi in crescita", "8-K", ["2.02"])
    assert c["segnali_allarme"][0]["tipo"] == "diluizione" and c["link"] == "https://sec.test/b"
    err, out = await call({"symbol": "AAPL", "since": "2026-12-01", "limit": "5"})
    assert not err and [c["data"] for c in out["cards"]] == ["2026-12-04"]
    err, out = await call({"symbol": "AAPL", "limit": 1})
    assert not err and out["count"] == 1
    err, out = await call({"symbol": "   "})
    assert err
    err, out = await call({"symbol": "AAPL", "since": "2026-13-01"})
    assert err


def test_roles():
    for role in ("portfolio_manager", "risk_manager", "market_analyst", "news_analyst"):
        assert "get_document_cards" in ROLE_TOOLS[role], role
    for role in ("execution_supervisor", "notifier", "ceo"):
        assert "get_document_cards" not in ROLE_TOOLS[role], role
