"""The Ricerca notturna's portal API (`/api/ricerca`) and MCP tools (get_research_candidates, add_research_family)."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_admin_users import env  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.agents.service import create_agent
from smtrading.common.db import make_engine
from smtrading.ricerca.models import RicercaCandidata, RicercaFamiglia, RicercaNotte
from smtrading.seed import run_seed

NOW = datetime.now(UTC)


async def _fill(s):
    await run_seed(s)
    s.add(RicercaNotte(notte=date(2026, 12, 14), stato="completata", famiglie=200, combinazioni=41280,
                       candidate=2, scartate=150, secondi=28000, avvisi=[]))
    s.add(RicercaFamiglia(chiave="nuova|rsi|media|nessuno|p:x", tipo="nuova", strategia="combinata",
                          nome="RSI e media", ricetta={}, simboli=["AAPL"], valuta="USD"))
    s.add(RicercaFamiglia(chiave="mp|donchian|AAPL", tipo="messa_a_punto", strategia="donchian_breakout",
                          nome="Donchian su AAPL", ricetta={}, simboli=["AAPL"], valuta="USD",
                          verdetto="non_funziona", motivo="2 finestre su 6 positive", verdetto_at=NOW))
    await s.flush()
    for i, (stato, dsr) in enumerate((("in_attesa", 0.96), ("in_prova", 0.99), ("in_attesa", 0.97))):
        s.add(RicercaCandidata(ref=f"RIC-{900 + i}", famiglia="nuova|rsi|media|nessuno|p:x",
                               notte=date(2026, 12, 14), nome=f"Candidata {i}", descrizione="Entrata RSI 2 sotto 10",
                               strategia="combinata", params={}, simboli=["AAPL"], valuta="USD",
                               metriche={"oos": {"cagr_pct": "9.4"}}, controlli={"plateau": True}, dsr=dsr,
                               stato=stato, in_attesa_dal=NOW - timedelta(days=i)))
    await s.commit()


async def test_get_ricerca_shape(env):
    email, _ = await env.add_user("viewer")
    async with env.sm() as s:
        await _fill(s)
    c = await env.client(email)
    r = await c.get("/api/ricerca")
    assert r.status_code == 200, r.text
    b = r.json()
    assert set(b) == {"notti", "candidate", "attesa", "in_prova", "non_funziona", "suggerite", "soglie"}
    assert b["notti"][0]["combinazioni"] == 41280 and b["notti"][0]["notte"] == "2026-12-14"
    assert [c["ref"] for c in b["attesa"]] == ["RIC-902", "RIC-900"]
    assert [c["ref"] for c in b["in_prova"]] == ["RIC-901"]
    assert {c["ref"] for c in b["candidate"]} >= {"RIC-900", "RIC-901", "RIC-902"}
    assert b["non_funziona"][0]["chiave"] == "mp|donchian|AAPL" and "2 finestre" in b["non_funziona"][0]["motivo"]
    assert b["soglie"]["max_in_prova"] == 6 and b["soglie"]["min_dsr"] == 0.95
    r = await c.get("/api/ricerca?stato=in_prova")
    assert [c["ref"] for c in r.json()["candidate"]] == ["RIC-901"]


async def test_post_family_admin_only(env):
    viewer, _ = await env.add_user("viewer")
    admin, _ = await env.add_user("admin")
    async with env.sm() as s:
        await run_seed(s)
        await s.commit()
    body = {"strategia": "combinata", "simboli": ["aapl", "MSFT"], "entrata": "rsi", "uscita": "media",
            "filtro": "trend", "nota": "rimbalzi brevi"}
    cv = await env.client(viewer)
    assert (await cv.post("/api/ricerca/famiglie", json=body)).status_code == 403
    ca = await env.client(admin)
    r = await ca.post("/api/ricerca/famiglie", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["chiave"].startswith("sug|") and r.json()["simboli"] == ["AAPL", "MSFT"]
    bad = await ca.post("/api/ricerca/famiglie", json={**body, "simboli": ["NONEXISTENT1"]})
    assert bad.status_code == 400 and "simbol" in bad.text
    bad = await ca.post("/api/ricerca/famiglie", json={**body, "strategia": "buy_and_hold"})
    assert bad.status_code == 400
    async with env.sm() as s:
        audit = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == "admin:ricerca_famiglia"))).all()
        assert audit and audit[-1].params["by"] == admin
        fam = await s.get(RicercaFamiglia, r.json()["chiave"])
        assert fam.suggerita_da == admin and fam.nota == "rimbalzi brevi"


@pytest.fixture
async def mcp_env(mcp_server, mcp_call, mcp_list_tools):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await _fill(s)

    async def agent(name):
        async with AsyncSession(engine, expire_on_commit=False) as s:
            _, token = await create_agent(s, name)
            await s.commit()
        return token

    yield mcp_server, agent, mcp_call, mcp_list_tools, engine
    await engine.dispose()


async def test_mcp_tools_by_role(mcp_env):
    server, agent, call, list_tools, engine = mcp_env
    ceo, exp, pm = await agent("CEO"), await agent("Sperimentatore"), await agent("Portfolio Manager")
    ceo_tools = await list_tools(server.url, ceo)
    assert "get_research_candidates" in ceo_tools and "add_research_family" not in ceo_tools
    assert "get_research_candidates" not in await list_tools(server.url, pm)
    err, out = await call(server.url, ceo, "get_research_candidates", {"stato": "in_attesa"})
    assert not err, out
    assert [c["ref"] for c in out["candidate"]] == ["RIC-902", "RIC-900"]
    assert out["non_funziona"][0]["chiave"] == "mp|donchian|AAPL"
    err, out = await call(server.url, exp, "add_research_family",
                          {"strategia": "rsi_reversion", "simboli": ["AAPL"], "nota": "periodo corto"})
    assert not err, out
    assert out["chiave"].startswith("sug|rsi_reversion")
    err, out = await call(server.url, exp, "add_research_family", {"strategia": "boh", "simboli": ["AAPL"]})
    assert err and out["code"] == "INVALID_ORDER"
    err, out = await call(server.url, ceo, "add_research_family", {"strategia": "rsi_reversion", "simboli": ["AAPL"]})
    assert err
    async with AsyncSession(engine) as s:
        fam = (await s.scalars(select(RicercaFamiglia).where(RicercaFamiglia.suggerita_da.is_not(None)))).all()
        assert len(fam) == 1 and fam[0].suggerita_da == "Sperimentatore"
