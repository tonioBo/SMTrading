"""Portal «Sperimentatore»: a viewer reads the Laboratorio (`GET /api/lab`) and the frozen
code of a lab strategy (`GET /api/lab/{ref}/code`); nothing there writes."""

import asyncio
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Decision
from smtrading.agents.service import create_agent
from smtrading.backtest.models import Backtest, BacktestStatus
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.engine.quotesource import FakeMarketData
from smtrading.lab import nightly
from smtrading.lab.declaration import parse_declaration
from smtrading.lab.models import LabNight, LabSignal
from smtrading.lab.runner import create_lab_strategy
from smtrading.portfolios.service import create_portfolio
from smtrading.seed import run_seed

PASSWORD = "correct-horse-battery"
CODE = "def signals(data):\n    return {s: ['hold'] * len(data.days(s)) for s in data.universe}\n"


def _decl(desc: str) -> dict:
    return {"universe": ["AAPL", "MSFT"], "description": desc, "sets": ["bars_1d"],
            "macro_series": [], "warmup_days": 0, "stop_pct": None}


@pytest.fixture
async def sm(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    get_settings.cache_clear()
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await s.commit()
    yield sm
    await engine.dispose()


async def _world(sm, email: str) -> dict:
    from smtrading.admin.auth import hash_password
    from smtrading.admin.models import AdminUser

    async with sm() as s:
        exp, _ = await create_agent(s, "Sperimentatore")
        ceo, _ = await create_agent(s, "CEO")
        lab = await create_portfolio(s, name="Laboratorio", initial_cash=Decimal(20000))
        lab.lab = True
        a = await create_lab_strategy(s, exp.id, CODE, parse_declaration(
            _decl("Compra i titoli che salgono da tre giorni di fila")))
        b = await create_lab_strategy(s, exp.id, CODE + "# b\n", parse_declaration(
            _decl("Compra dopo un calo forte e vende al rimbalzo")))
        c = await create_lab_strategy(s, exp.id, CODE + "# c\n", parse_declaration(
            _decl("Una prova che guarda il futuro, da respingere")))
        t0 = datetime.now(UTC) - timedelta(days=10)
        s.add_all([
            Decision(agent_id=ceo.id, kind="strategy", summary="in Laboratorio",
                     reason="metriche fuori campione buone",
                     details={"ref": a.ref, "status": "sperimentale"}, created_at=t0),
            Decision(agent_id=ceo.id, kind="strategy", summary="in Laboratorio",
                     details={"ref": b.ref, "status": "sperimentale"}, created_at=t0),
            Decision(agent_id=ceo.id, kind="strategy", summary="promossa",
                     details={"ref": b.ref, "status": "new"},
                     created_at=t0 + timedelta(days=2)),
            Decision(agent_id=ceo.id, kind="strategy", summary="ritirata",
                     reason="due notti senza segnali",
                     details={"ref": b.ref, "status": "ritirata"},
                     created_at=t0 + timedelta(days=5)),
        ])
        dev = Backtest(agent_id=exp.id, strategy="lab", symbols=["AAPL"], timeframe="1d",
                       start=t0 - timedelta(days=700), end=t0 - timedelta(days=400),
                       initial_cash=Decimal(4000), params={"lab_ref": a.ref, "kind": "sviluppo"},
                       status=BacktestStatus.completed, warnings=[],
                       result={"metrics": {"total_return_pct": "4.2"}, "trades": []})
        bad = Backtest(agent_id=exp.id, strategy="lab", symbols=["AAPL"], timeframe="1d",
                       start=t0 - timedelta(days=700), end=t0 - timedelta(days=400),
                       initial_cash=Decimal(4000), params={"lab_ref": c.ref, "kind": "sviluppo"},
                       status=BacktestStatus.failed, warnings=[],
                       error="INVALID_ORDER: Il segnale di AAPL del 03/02/2024 cambia quando si "
                             "aggiungono i dati successivi: la strategia usa informazioni future.")
        s.add_all([dev, bad])
        s.add_all([
            LabSignal(ref=a.ref, day=date(2026, 12, 3), symbol="AAPL", signal="hold"),
            LabSignal(ref=a.ref, day=date(2026, 12, 4), symbol="AAPL", signal="buy"),
            LabSignal(ref=a.ref, day=date(2026, 12, 4), symbol="MSFT", signal="hold"),
            LabNight(ref=a.ref, day=date(2026, 12, 3), status="ok"),
            LabNight(ref=a.ref, day=date(2026, 12, 4), status="errore",
                     message="ZeroDivisionError: division by zero"),
        ])
        s.add(AdminUser(email=email, password_hash=await hash_password(PASSWORD),
                        role="viewer"))
        await s.commit()
        return {"a": a.ref, "b": b.ref, "c": c.ref, "lab": lab.id, "dev": dev.id, "bad": bad.id,
                "sha": a.sha256}


@pytest.fixture
async def client(sm, redis_url):
    from smtrading.api.main import create_app
    from smtrading.mcp.runtime import McpRuntime

    qs = FakeMarketData()
    app = create_app(runtime_factory=lambda sm_, redis_: McpRuntime(sm_, redis_, qs, qs))
    started, stop = asyncio.Event(), asyncio.Event()

    async def run_lifespan():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    lifespan = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(started.wait(), 15)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            yield c, app
    finally:
        stop.set()
        await lifespan


async def _login(c, email):
    r = await c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text


async def test_lab_overview_shape(sm, client):
    c, app = client
    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    w = await _world(sm, email)
    await app.state.redis.set(nightly.QUEUE_KEY, json.dumps({"queued": 2, "at": "x"}))
    assert (await c.get("/api/lab")).status_code == 401
    await _login(c, email)
    r = await c.get("/api/lab")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"strategies", "recent_runs", "nights", "laboratorio", "prove", "consumption",
                         "cage", "slots_free", "guard"}
    by = {x["ref"]: x for x in body["strategies"]}
    a, b, cc = by[w["a"]], by[w["b"]], by[w["c"]]
    assert a["status"] == "sperimentale" and a["active"] is True
    assert a["reason"] == "metriche fuori campione buone"
    assert a["promoted_at"] is None and a["retired_at"] is None and a["created_at"]
    assert a["criteria"]["closed_trades"] == 0 and a["criteria"]["met"]["giorni"] is False
    assert a["development"]["backtest_id"] == str(w["dev"])
    assert a["signals_day"] == "2026-12-04"
    assert a["signals"] == [{"symbol": "AAPL", "signal": "buy"},
                            {"symbol": "MSFT", "signal": "hold"}]
    assert a["sha256"] == w["sha"] and "code" not in a
    assert b["status"] == "ritirata" and b["promoted_at"] and b["retired_at"]
    assert b["reason"] == "due notti senza segnali"
    assert cc["status"] == "in_prova" and cc["reason"] is None and cc["signals"] == []
    assert body["slots_free"] == 4
    runs = {x["backtest_id"]: x for x in body["recent_runs"]}
    assert runs[str(w["bad"])]["lookahead"] == "sbirciata"
    assert runs[str(w["bad"])]["error"].startswith("Il segnale di AAPL")
    assert runs[str(w["bad"])]["lab_ref"] == w["c"] and runs[str(w["bad"])]["kind"] == "sviluppo"
    assert runs[str(w["dev"])]["lookahead"] is None
    assert runs[str(w["dev"])]["metrics"] == {"total_return_pct": "4.2"}
    assert [(n["day"], n["status"]) for n in body["nights"]] == [
        ("2026-12-04", "errore"), ("2026-12-03", "ok")]
    lab = body["laboratorio"]
    assert lab["portfolio_id"] == str(w["lab"]) and lab["name"] == "Laboratorio"
    assert Decimal(lab["equity_eur"]) == Decimal(20000) and lab["positions"] == []
    assert body["consumption"] == {"attempts_this_month": 3, "runs_today": 2}
    cage = body["cage"]
    assert cage["queued_jobs"] == 2 and cage["up"] is True and cage["last_night"] == "2026-12-04"
    assert cage["last_error"]["ref"] == w["a"]
    assert body["guard"]["threshold"] == 70 and body["guard"]["state"] is None


async def test_code_endpoint_read_only(sm, client):
    c, _ = client
    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    w = await _world(sm, email)
    await _login(c, email)
    r = await c.get(f"/api/lab/{w['a'].lower()}/code")
    assert r.status_code == 200, r.text
    assert r.json() == {"ref": w["a"], "sha256": w["sha"], "code": CODE}
    assert (await c.get("/api/lab/LAB-999/code")).status_code == 404
    for method in ("post", "put", "delete"):
        r = await getattr(c, method)(f"/api/lab/{w['a']}/code")
        assert r.status_code == 405, (method, r.status_code)
    assert (await c.post("/api/lab")).status_code == 405
