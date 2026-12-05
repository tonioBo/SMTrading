"""The lab tools on the live fixture server: run_lab_backtest, run_lab_holdout,
get_lab_status, get_lab_code, and the Sperimentatore's role."""

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Decision
from smtrading.agents.service import create_agent
from smtrading.backtest.models import Backtest, BacktestStatus
from smtrading.common.db import make_engine
from smtrading.lab.models import LabNight, LabSignal, LabStrategy
from smtrading.seed import run_seed

CODE = "def signals(data):\n    return {s: ['hold'] * len(data.days(s)) for s in data.universe}\n"
DECL = {"universe": ["aapl"], "description": "Tiene sempre, per provare gli strumenti del laboratorio",
        "from_date": "2022-01-03", "to_date": "2024-06-28"}


@pytest.fixture
async def env(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        await s.commit()

    async def agent(name):
        async with AsyncSession(engine, expire_on_commit=False) as s:
            a, token = await create_agent(s, name)
            await s.commit()
        return a, token

    async def call(tool, args=None, token=None):
        return await mcp_call(mcp_server.url, token or mcp_server.token, tool, args or {})

    yield {"call": call, "agent": agent, "engine": engine, "server": mcp_server}
    await engine.dispose()


async def test_run_lab_backtest_queues_and_counts_attempts(env):
    exp, token = await env["agent"]("Sperimentatore")
    err, out = await env["call"]("run_lab_backtest", {"code": CODE, **DECL}, token)
    assert not err, out
    assert out["status"] == "queued" and out["lab_ref"].startswith("LAB-")
    assert out["attempts_this_month"] == 1 and out["warnings"] == []
    # the same code again: same strategy, no new attempt; another code: a new attempt
    err, again = await env["call"]("run_lab_backtest", {"code": CODE, **DECL}, token)
    assert not err and again["lab_ref"] == out["lab_ref"] and again["attempts_this_month"] == 1
    err, other = await env["call"]("run_lab_backtest",
                                   {"code": CODE + "# v2\n", **DECL, "to_date": "2099-01-01"}, token)
    assert not err and other["lab_ref"] != out["lab_ref"] and other["attempts_this_month"] == 2
    assert any("prova finale" in w for w in other["warnings"])
    async with AsyncSession(env["engine"]) as s:
        bt = await s.get(Backtest, out["backtest_id"])
        assert bt.strategy == "lab" and bt.agent_id == exp.id and bt.symbols == ["AAPL"]
        assert bt.params["lab_ref"] == out["lab_ref"] and bt.params["kind"] == "sviluppo"
    # the results come from get_backtest, as for every backtest of the agent
    err, got = await env["call"]("get_backtest", {"backtest_id": out["backtest_id"]}, token)
    assert not err and got["strategy"] == "lab" and got["status"] == "queued"
    err, code = await env["call"]("get_lab_code", {"lab_ref": out["lab_ref"].lower()}, token)
    assert not err and code["code"] == CODE and code["ref"] == out["lab_ref"]
    assert len(code["sha256"]) == 64

    err, bad = await env["call"]("run_lab_backtest", {"code": "x = 1", **DECL}, token)
    assert err and bad["code"] == "INVALID_ORDER" and bad["details"]["field"] == "code"
    err, bad = await env["call"]("run_lab_backtest", {"code": CODE, **DECL, "description": "corta"},
                                 token)
    assert err and bad["code"] == "INVALID_ORDER" and bad["details"]["field"] == "description"


async def test_only_experimenter_runs_lab(env):
    _, pm = await env["agent"]("Portfolio Manager")
    err, out = await env["call"]("run_lab_backtest", {"code": CODE, **DECL}, pm)
    assert err and out["code"] == "FORBIDDEN"
    err, out = await env["call"]("get_lab_status", {}, pm)
    assert not err and out["strategies"] == []
    err, out = await env["call"]("get_lab_code", {"lab_ref": "LAB-1"}, pm)
    assert err and out["code"] == "FORBIDDEN"


async def test_holdout_tool_once(env):
    _, token = await env["agent"]("Sperimentatore")
    _, other = await env["agent"]("SPERIMENTATORE")
    err, out = await env["call"]("run_lab_backtest", {"code": CODE, **DECL}, token)
    assert not err
    err, early = await env["call"]("run_lab_holdout", {"lab_ref": out["lab_ref"]}, token)
    assert err and "prova di sviluppo" in early["message"]  # the development run is queued
    async with AsyncSession(env["engine"]) as s:
        (await s.get(Backtest, out["backtest_id"])).status = BacktestStatus.completed
        await s.commit()
    err, bad = await env["call"]("run_lab_holdout", {"lab_ref": out["lab_ref"]}, other)
    assert err and bad["code"] == "FORBIDDEN"
    err, hold = await env["call"]("run_lab_holdout", {"lab_ref": out["lab_ref"]}, token)
    assert not err and hold["status"] == "queued" and hold["lab_ref"] == out["lab_ref"]
    err, again = await env["call"]("run_lab_holdout", {"lab_ref": out["lab_ref"]}, token)
    assert err and again["code"] == "INVALID_ORDER" and "una sola volta" in again["message"]
    err, missing = await env["call"]("run_lab_holdout", {"lab_ref": "LAB-99999"}, token)
    assert err and missing["code"] == "NOT_FOUND"
    async with AsyncSession(env["engine"]) as s:
        bt = await s.get(Backtest, hold["backtest_id"])
        assert bt.params["kind"] == "holdout"


async def test_lab_status_shapes(env):
    _, token = await env["agent"]("Sperimentatore")
    ceo_agent, ceo = await env["agent"]("CEO")
    err, a = await env["call"]("run_lab_backtest", {"code": CODE, **DECL}, token)
    err, b = await env["call"]("run_lab_backtest", {"code": CODE + "# b\n", **DECL}, token)
    async with AsyncSession(env["engine"]) as s:
        s.add(Decision(agent_id=ceo_agent.id, kind="strategy", summary="sperimentale",
                       details={"ref": a["lab_ref"], "status": "sperimentale"}))
        s.add(LabSignal(ref=a["lab_ref"], day=date(2026, 12, 3), symbol="AAPL", signal="hold"))
        s.add(LabSignal(ref=a["lab_ref"], day=date(2026, 12, 4), symbol="AAPL", signal="buy"))
        s.add(LabNight(ref=a["lab_ref"], day=date(2026, 12, 4), status="ok"))
        s.add(LabNight(ref=a["lab_ref"], day=date(2026, 12, 5), status="errore"))
        await s.commit()
    err, out = await env["call"]("get_lab_status", {}, ceo)
    assert not err, out
    assert out["slots_free"] == 4 and out["attempts_this_month"] == 0
    by = {x["ref"]: x for x in out["strategies"]}
    assert set(by) == {a["lab_ref"], b["lab_ref"]}
    sa, sb = by[a["lab_ref"]], by[b["lab_ref"]]
    assert sa["status"] == "sperimentale" and sa["active"] is True
    assert sa["last_signals_day"] == "2026-12-04" and sa["nights_without_signals"] == 1
    assert sa["criteria"]["closed_trades"] == 0 and "met" in sa["criteria"]
    assert sa["universe"] == ["AAPL"] and len(sa["sha256"]) == 64
    assert sb["status"] == "in_prova" and sb["criteria"] is None and sb["last_signals_day"] is None
    # the runs in short, for the CEO (get_backtest is the owner's)
    assert sa["development"]["status"] == "queued" and sa["development"]["kind"] == "sviluppo"
    assert sa["development"]["backtest_id"] == a["backtest_id"]
    assert sa["development"]["from_date"] == "2022-01-03" and sa["holdout"] is None
    err, one = await env["call"]("get_lab_status", {"lab_ref": b["lab_ref"]}, token)
    assert not err and [x["ref"] for x in one["strategies"]] == [b["lab_ref"]]
    assert one["attempts_this_month"] == 2
    async with AsyncSession(env["engine"]) as s:
        assert len((await s.scalars(select(LabStrategy))).all()) == 2
