"""Uso n. 8 seen from outside: the agents' MCP tools (get_call_summary read only; request_call_summary FORBIDDEN while
the owner keeps the agents' requests off, capped at 10 a day) and the portal's `/api/conference-call` (reads for
every user, writes admin only and audited), plus the job's switch and model on «Elaborazioni GPU»."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_admin_users import env  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.common.db import make_engine
from smtrading.conferencecall import servizio
from smtrading.conferencecall import settings as cc
from smtrading.conferencecall.models import ConferenceCall
from smtrading.useractivity.catalog import ROUTE_ACTIONS

CARD = {"sintesi": "Buon trimestre.", "numeri": [{"voce": "Ricavi", "valore": "3,2", "citazione": "c",
                                                  "verificato": True}], "numeri_verificati": 1, "numeri_totali": 1}


async def _with_db(db_url, fn):
    engine = make_engine(db_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as s:
            out = await fn(s)
            await s.commit()
            return out
    finally:
        await engine.dispose()


async def test_mcp_get_call_summary_reads_the_ready_card(mcp_server, mcp_call):
    async def setup(s):
        row, _ = await servizio.richiedi(s, symbol="ACME", fonte="manuale", testo="Operator: hello.", periodo="2026-Q3")
        row.stato, row.scheda, row.modello_llm = "pronta", CARD, "qwen3-14b"
        await servizio.richiedi(s, symbol="ACME", fonte="manuale", audio_url="https://ir.example.com/q4.mp3")

    await _with_db(mcp_server.db_url, setup)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_call_summary", {"symbol": "acme"})
    assert not err, out
    assert out["symbol"] == "ACME" and out["summary"]["card"]["numeri_verificati"] == 1
    assert out["summary"]["period"] == "2026-Q3" and out["summary"]["model"] == "qwen3-14b"
    assert len(out["pending"]) == 1 and out["pending"][0]["transcribed"] is False
    assert "never an order signal" in out["note"] and "transcript" not in out["summary"]
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_call_summary", {"symbol": "ZZZ"})
    assert not err and out["summary"] is None and out["pending"] == []


async def test_mcp_request_off_then_on_and_capped(mcp_server, mcp_call):
    args = {"symbol": "ACME", "transcript_url": "https://www.sec.gov/Archives/edgar/data/1/x/ex99.htm"}
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "request_call_summary", args)
    assert err and out["code"] == "FORBIDDEN"

    async def switch_on(s):
        await cc.save_fonti(s, {"richieste_agenti": True})

    await _with_db(mcp_server.db_url, switch_on)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "request_call_summary", args)
    assert not err, out
    assert out["queued"] is True and out["status"] == "in_coda" and out["symbol"] == "ACME"
    err, again = await mcp_call(mcp_server.url, mcp_server.token, "request_call_summary", args)
    assert not err and again["queued"] is False and again["id"] == out["id"]
    err, bad = await mcp_call(mcp_server.url, mcp_server.token, "request_call_summary",
                              {"symbol": "ACME", "audio_url": "http://ir.example.com/a.mp3"})
    assert err and bad["code"] == "INVALID_ORDER"

    async def fill(s):
        for i in range(servizio.AGENT_DAILY_MAX):
            await servizio.richiedi(s, symbol="ACME", fonte="agente", audio_url=f"https://ir.example.com/{i}.mp3")

    await _with_db(mcp_server.db_url, fill)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "request_call_summary",
                              {"symbol": "ACME", "audio_url": "https://ir.example.com/new.mp3"})
    assert err and out["code"] == "RATE_LIMITED"

    async def rows(s):
        return (await s.scalars(select(ConferenceCall).where(ConferenceCall.fonte == "agente"))).all()

    got = await _with_db(mcp_server.db_url, rows)
    assert len(got) == servizio.AGENT_DAILY_MAX + 1 and got[0].richiesta_da.startswith("agent:")


async def admin_client(env):
    email, _ = await env.add_user("admin")
    return await env.client(email)


async def test_portal_defaults_requests_and_settings(env):
    c = await admin_client(env)
    b = (await c.get("/api/conference-call")).json()
    assert b["interruttore"] is False and b["modello"] is None and b["calls"] == [] and b["in_coda"] == 0
    assert b["fonti"] == {"sec_edgar": False, "richieste_agenti": False}
    assert b["asr"] == {"base_url": None, "model": None, "timeout_s": None}

    r = await c.post("/api/conference-call", json={"simbolo": "acme", "audio_url": "https://ir.example.com/q3.mp3",
                                                   "periodo": "2026-Q3", "data_call": "2026-12-09"})
    assert r.status_code == 200, r.text
    call = r.json()["call"]
    assert r.json()["nuova"] is True and call["simbolo"] == "ACME" and call["stato"] == "in_coda"
    assert (await c.post("/api/conference-call", json={"simbolo": "ACME", "audio_url": "http://x/a"})).status_code == 400
    assert (await c.post("/api/conference-call", json={"simbolo": "ACME"})).status_code == 400
    r = await c.post("/api/conference-call", json={"simbolo": "ACME", "testo": "Operator: hello."})
    tid = r.json()["call"]["id"]
    one = (await c.get(f"/api/conference-call/{tid}")).json()
    assert one["trascrizione"] == "Operator: hello." and one["trascrizione_da"] == "testo"
    assert "trascrizione" not in (await c.get("/api/conference-call")).json()["calls"][0]
    assert (await c.get("/api/conference-call/999999")).status_code == 404

    r = await c.put("/api/conference-call/impostazioni", json={"asr_url": "http://host.docker.internal:8091",
                                                               "asr_model": "whisper-large-v3-turbo",
                                                               "sec_edgar": True})
    assert r.status_code == 200, r.text
    assert r.json()["asr"]["base_url"] == "http://host.docker.internal:8091"
    assert r.json()["fonti"] == {"sec_edgar": True, "richieste_agenti": False}
    r = await c.put("/api/conference-call/impostazioni", json={"asr_url": None})
    assert r.json()["asr"]["base_url"] is None and r.json()["asr"]["model"] == "whisper-large-v3-turbo"
    assert (await c.put("/api/conference-call/impostazioni", json={"asr_url": "ftp://x"})).status_code == 400
    assert (await c.put("/api/conference-call/impostazioni", json={})).status_code == 400
    async with env.sm() as s:
        methods = {a.method for a in (await s.scalars(select(McpAuditLog))).all()}
    assert {"admin:conference_call", "admin:conference_call_impostazioni"} <= methods
    assert ROUTE_ACTIONS[("POST", "/api/conference-call")] == "system.conference_call"
    assert ROUTE_ACTIONS[("PUT", "/api/conference-call/impostazioni")] == "system.conference_call_settings"

    email, _ = await env.add_user("viewer")
    v = await env.client(email)
    assert (await v.get("/api/conference-call")).status_code == 200
    assert (await v.post("/api/conference-call", json={"simbolo": "ACME", "testo": "x"})).status_code == 403
    assert (await v.put("/api/conference-call/impostazioni", json={"sec_edgar": False})).status_code == 403


async def test_gpu_page_switch_and_model_of_the_job(env):
    c = await admin_client(env)
    b = (await c.get("/api/elaborazioni-gpu")).json()
    assert b["interruttori"]["conference_call"] is False and b["modelli"]["scelti"]["conference_call"] is None
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"conference_call": True})
    assert r.status_code == 200 and r.json()["interruttori"]["conference_call"] is True
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"conference_call": "qwen3-14b"})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["conference_call"] == "qwen3-14b"
    assert r.json()["modelli"]["scelti"]["classificazione"] == "qwen3-4b-instruct-2507"  # untouched
    assert (await c.get("/api/conference-call")).json()["modello"] == "qwen3-14b"
