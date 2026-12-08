"""Lab backtests end to end on the database, with a fake cage answering from Python."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.agents.models import Agent
from smtrading.backtest.models import Backtest, BacktestStatus
from smtrading.backtest.runner import BacktestRunner
from smtrading.common.db import make_engine
from smtrading.common.errors import SMTError
from smtrading.lab import jobs
from smtrading.lab.declaration import parse_declaration
from smtrading.lab.models import LabStrategy
from smtrading.lab.runner import (
    attempts_this_month,
    create_lab_strategy,
    enqueue_lab_backtest,
)

D0 = date(2022, 1, 3)
DAYS = [D0 + timedelta(days=i) for i in range(400) if (D0 + timedelta(days=i)).weekday() < 5]
CODE = "def signals(data):\n    return {}\n"


def decide(name: str, days: list[str], peek: bool, universe=("AAA",)) -> dict:
    """buy on every 10th day, sell 5 days later; a peeking strategy changes the last day of
    a cut run (it 'needed' tomorrow's data)."""
    out = {}
    for i, d in enumerate(days):
        out[d] = "buy" if i % 10 == 0 else "sell" if i % 10 == 5 else "hold"
    if peek and name.startswith("cut-") and days:
        out[days[-1]] = "sell" if out[days[-1]] != "sell" else "buy"
    return {sym: out for sym in universe}


async def fake_cage(root: Path, peek: bool, stop: asyncio.Event):
    while not stop.is_set():
        for job in root.iterdir():
            if (job / "READY").exists() and not (job / "DONE").exists():
                req = json.loads((job / "request.json").read_text())
                runs = {}
                for r in req["runs"]:
                    last = r["cutoff"] or req["end"]
                    days = [d.isoformat() for d in DAYS
                            if req["start"] <= d.isoformat() <= last]
                    runs[r["name"]] = {"status": "ok", "signals": decide(r["name"], days, peek,
                                                                         req["universe"]),
                                       "error": None, "seconds": 0.01}
                (job / "result.json").write_text(json.dumps({"runs": runs}))
                (job / "DONE").touch()
        await asyncio.sleep(0.05)


@pytest.fixture
async def env(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "LAB_JOBS", tmp_path)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        agent = Agent(name="Sperimentatore", token_prefix="labtst01", token_hash="x")
        s.add(agent)
        await s.flush()
        for i, d in enumerate(DAYS):
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES ('AAA', :d, :ts, :p, :p, :p, :p, 100, 'alpaca')"),
                {"d": d, "ts": datetime(d.year, d.month, d.day, tzinfo=UTC),
                 "p": Decimal(100 + (i % 7))})
        await s.commit()
    yield sm, agent.id, tmp_path
    await engine.dispose()


async def _run(sm, tmp_path, bt_id, peek=False):
    stop = asyncio.Event()
    task = asyncio.create_task(fake_cage(tmp_path, peek, stop))
    try:
        await BacktestRunner(sm, router=None)._execute(bt_id)
    finally:
        stop.set()
        await task
    async with sm() as s:
        return await s.get(Backtest, bt_id)


async def _strategy(sm, agent_id, code=CODE, universe=("AAA",)):
    decl = parse_declaration({"universe": list(universe),
                              "description": "Compra ogni dieci giorni."})
    async with sm() as s:
        ls = await create_lab_strategy(s, agent_id, code, decl)
        await s.commit()
        return ls


async def test_same_code_same_ref(env):
    sm, agent_id, _ = env
    a = await _strategy(sm, agent_id)
    b = await _strategy(sm, agent_id)
    assert a.ref == b.ref and a.ref.startswith("LAB-")
    await _strategy(sm, agent_id, CODE + "# altra\n")
    async with sm() as s:
        assert await attempts_this_month(s, agent_id) == 2


async def test_lab_backtest_completes_with_metrics(env):
    sm, agent_id, root = env
    ls = await _strategy(sm, agent_id)
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ls.ref, "sviluppo",
                                        DAYS[0], DAYS[-1], today=date(2026, 12, 5))
        await s.commit()
    done = await _run(sm, root, bt.id)
    assert done.status == BacktestStatus.completed, done.error
    assert done.result["metrics"]["trades"] > 10
    assert done.result["lab"]["ref"] == ls.ref
    assert done.result["lab"]["cutoffs"] >= 12
    assert Decimal(done.initial_cash) == Decimal(4000)
    assert list(root.iterdir()) == []  # job folder cleaned


async def test_lab_backtest_peeking_fails_with_italian_message(env):
    sm, agent_id, root = env
    ls = await _strategy(sm, agent_id)
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ls.ref, "sviluppo",
                                        DAYS[0], DAYS[-1], today=date(2026, 12, 5))
        await s.commit()
    done = await _run(sm, root, bt.id, peek=True)
    assert done.status == BacktestStatus.failed
    assert "informazioni future" in done.error and "AAA" in done.error


async def test_holdout_once_per_code(env):
    sm, agent_id, _ = env
    ls = await _strategy(sm, agent_id)
    await _passed_development(sm, agent_id, ls.ref)
    async with sm() as s:
        await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        await s.commit()
    async with sm() as s:
        with pytest.raises(SMTError) as e:
            await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        assert "già fatta" in e.value.message
        row = (await s.execute(select(LabStrategy).where(LabStrategy.ref == ls.ref))).scalar_one()
        assert row.holdout_backtest_id is not None


async def test_a_cancelled_data_build_leaves_no_job_folder(env, monkeypatch):
    """I-7: the worker stopping while it writes the data does not leave half a job behind."""
    from smtrading.lab import runner as lab_runner
    from smtrading.lab.runner import compute_lab
    sm, agent_id, root = env
    ls = await _strategy(sm, agent_id)
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ls.ref, "sviluppo",
                                        DAYS[0], DAYS[-1], today=date(2026, 12, 5))
        await s.commit()

    async def half(session, decl, start, end, job):
        (job / "data").mkdir(parents=True)
        (job / "data" / "bars_1d.parquet").write_bytes(b"half")
        raise asyncio.CancelledError

    monkeypatch.setattr(lab_runner, "build_job_data", half)
    with pytest.raises(asyncio.CancelledError):
        await compute_lab(BacktestRunner(sm, router=None), bt.id)
    assert list(root.iterdir()) == []


async def _passed_development(sm, agent_id, ref, status=BacktestStatus.completed):
    """A development run of ``ref`` that ended with ``status`` (completed: no look-ahead)."""
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ref, "sviluppo", DAYS[0], DAYS[-1],
                                        today=date(2026, 12, 5))
        bt.status = status
        await s.commit()
        return bt


async def test_holdout_needs_a_passed_development_run(env):
    """I-8b: no final run before a development run of the same code passed the check."""
    sm, agent_id, _ = env
    ls = await _strategy(sm, agent_id)
    async with sm() as s:
        with pytest.raises(SMTError) as e:
            await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
    assert "prova di sviluppo" in e.value.message
    await _passed_development(sm, agent_id, ls.ref, BacktestStatus.failed)
    async with sm() as s:
        with pytest.raises(SMTError):
            await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
    await _passed_development(sm, agent_id, ls.ref)
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        assert bt.params["kind"] == "holdout"


async def test_holdout_is_not_burned_by_an_infrastructure_failure(env, monkeypatch):
    """I-8a: the data could not be built: the final run can be asked again."""
    from smtrading.lab import runner as lab_runner
    sm, agent_id, root = env
    ls = await _strategy(sm, agent_id)
    await _passed_development(sm, agent_id, ls.ref)
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        await s.commit()

    async def too_big(session, decl, start, end, job):
        raise SMTError("INVALID_ORDER", "dati troppo grandi", {"field": "sets"})

    monkeypatch.setattr(lab_runner, "build_job_data", too_big)
    done = await _run(sm, root, bt.id)
    assert done.status == BacktestStatus.failed and "troppo grandi" in done.error
    async with sm() as s:
        row = (await s.execute(select(LabStrategy).where(LabStrategy.ref == ls.ref))).scalar_one()
        assert row.holdout_backtest_id is None
        again = await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        assert again.id != bt.id


async def test_holdout_failed_by_the_code_stays_done(env):
    sm, agent_id, root = env
    ls = await _strategy(sm, agent_id)
    await _passed_development(sm, agent_id, ls.ref)
    async with sm() as s:
        bt = await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        await s.commit()
    stop = asyncio.Event()

    async def broken_cage():
        while not stop.is_set():
            for job in root.iterdir():
                if (job / "READY").exists() and not (job / "DONE").exists():
                    req = json.loads((job / "request.json").read_text())
                    runs = {r["name"]: {"status": "error", "signals": {}, "seconds": 0.01,
                                        "error": "ZeroDivisionError"} for r in req["runs"]}
                    (job / "result.json").write_text(json.dumps({"runs": runs}))
                    (job / "DONE").touch()
            await asyncio.sleep(0.05)

    task = asyncio.create_task(broken_cage())
    try:
        await BacktestRunner(sm, router=None)._execute(bt.id)
    finally:
        stop.set()
        await task
    async with sm() as s:
        row = (await s.execute(select(LabStrategy).where(LabStrategy.ref == ls.ref))).scalar_one()
        assert row.holdout_backtest_id == bt.id
        assert (await s.get(Backtest, bt.id)).status == BacktestStatus.failed


async def test_lab_portfolio_runs_without_the_cost_check(env):
    """Several symbols go through the portfolio simulator: the lab passes its own sizing, with
    the round-trip cost check off (max_cost_pct 100) so a sleeve that lost ~10% is not
    refused every entry from then on (LAB-7 / LAB-9, 08/12); development and final run."""
    sm, agent_id, root = env
    async with sm() as s:
        for i, d in enumerate(DAYS):
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES ('BBB', :d, :ts, :p, :p, :p, :p, 100, 'alpaca')"),
                {"d": d, "ts": datetime(d.year, d.month, d.day, tzinfo=UTC),
                 "p": Decimal(50 + (i % 5))})
        await s.commit()
    ls = await _strategy(sm, agent_id, universe=("AAA", "BBB"))
    async with sm() as s:
        dev = await enqueue_lab_backtest(s, agent_id, ls.ref, "sviluppo",
                                         DAYS[0], DAYS[-1], today=date(2026, 12, 5))
        await s.commit()
    done = await _run(sm, root, dev.id)
    assert done.status == BacktestStatus.completed, done.error
    assert Decimal(done.result["sizing"]["max_cost_pct"]) == 100
    assert Decimal(done.result["sizing"]["stop_pct"]) == 5
    async with sm() as s:
        hold = await enqueue_lab_backtest(s, agent_id, ls.ref, "holdout", today=date(2023, 2, 1))
        await s.commit()
    final = await _run(sm, root, hold.id)
    assert final.status == BacktestStatus.completed, final.error
    assert Decimal(final.result["sizing"]["max_cost_pct"]) == 100
