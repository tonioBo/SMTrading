"""The nightly signals of the lab strategies on the database, with a fake cage answering from
Python (or no cage at all)."""

import asyncio
import json
import time as clock
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Activity, Decision
from smtrading.agents.models import Agent
from smtrading.common.db import make_engine
from smtrading.lab import jobs
from smtrading.lab.declaration import parse_declaration
from smtrading.lab.models import LabNight, LabSignal
from smtrading.lab.nightly import LabNightly
from smtrading.lab.runner import create_lab_strategy
from smtrading.risk.models import JobRun
from smtrading.telegram.models import TelegramOutbox

TODAY = date(2026, 12, 2)  # a Wednesday
DAYS = [TODAY - timedelta(days=i) for i in range(500, -1, -1)
        if (TODAY - timedelta(days=i)).weekday() < 5]
CODE = "def signals(data):\n    return {}\n"


def at(h: int, m: int, day: date = TODAY) -> datetime:
    """Rome local time in winter (UTC+1) as UTC."""
    return datetime(day.year, day.month, day.day, h - 1, m, tzinfo=UTC)


async def fake_cage(root: Path, stop: asyncio.Event, seen: list):
    """AAA: buy on the last day, sell the day before; BBB: sell on the last day."""
    while not stop.is_set():
        (root / ".heartbeat").touch()
        for job in root.iterdir():
            if (job / "READY").exists() and not (job / "DONE").exists():
                req = json.loads((job / "request.json").read_text())
                seen.append(req)
                days = [d.isoformat() for d in DAYS if req["start"] <= d.isoformat() <= req["end"]]
                aaa = {d: "hold" for d in days}
                aaa[days[-2]], aaa[days[-1]] = "sell", "buy"
                runs = {r["name"]: {"status": "ok", "error": None, "seconds": 0.01,
                                    "signals": {"AAA": aaa, "BBB": {days[-1]: "sell"}}}
                        for r in req["runs"]}
                (job / "result.json").write_text(json.dumps({"runs": runs}))
                (job / "DONE").touch()
        await asyncio.sleep(0.05)


@pytest.fixture
async def env(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "LAB_JOBS", tmp_path)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        agent = Agent(name="CEO", token_prefix="labnig01", token_hash="x")
        s.add(agent)
        await s.flush()
        for sym in ("AAA", "BBB"):
            for i, d in enumerate(DAYS):
                await s.execute(text(
                    "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, "
                    "provider) VALUES (:s, :d, :ts, :p, :p, :p, :p, 100, 'alpaca')"),
                    {"s": sym, "d": d, "ts": datetime(d.year, d.month, d.day, tzinfo=UTC),
                     "p": Decimal(100 + (i % 7))})
        await s.commit()
    yield sm, agent.id, tmp_path
    await engine.dispose()


async def strategy(sm, agent_id, n: int, status: str = "sperimentale") -> str:
    decl = parse_declaration({"universe": ["AAA", "BBB"], "warmup_days": 20,
                              "description": "Compra dopo un calo, vende dopo un rialzo"})
    async with sm() as s:
        ls = await create_lab_strategy(s, agent_id, CODE + f"# {n}\n", decl)
        s.add(Decision(agent_id=agent_id, kind="strategy", summary=status,
                       details={"ref": ls.ref, "status": status}))
        await s.commit()
        return ls.ref


async def with_cage(tmp_path, coro):
    stop, seen = asyncio.Event(), []
    task = asyncio.create_task(fake_cage(tmp_path, stop, seen))
    try:
        await coro
    finally:
        stop.set()
        await task
    return seen


async def outbox(sm) -> list[str]:
    async with sm() as s:
        return list(await s.scalars(select(TelegramOutbox.text)
                                    .where(TelegramOutbox.source == "system:lab")
                                    .order_by(TelegramOutbox.id)))


async def test_runs_once_per_day_after_2240(env):
    sm, agent_id, tmp = env
    ref = await strategy(sm, agent_id, 1)
    early = LabNightly(sm, clock=lambda: at(22, 39), heartbeat_max_s=5, poll_s=0.05)
    seen = await with_cage(tmp, early.tick())
    assert seen == []
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(LabNight)) == 0
    job = LabNightly(sm, clock=lambda: at(22, 41), heartbeat_max_s=5, poll_s=0.05)

    async def twice():
        await job.tick()
        await job.tick()
        # a restart the same evening: the day is done
        await LabNightly(sm, clock=lambda: at(23, 50), heartbeat_max_s=5, poll_s=0.05).tick()

    seen = await with_cage(tmp, twice())
    assert len(seen) == 1 and seen[0]["runs"] == [{"name": "full", "cutoff": None}]
    assert seen[0]["end"] == TODAY.isoformat() and seen[0]["start"] < "2025-10-29"
    async with sm() as s:
        [night] = (await s.scalars(select(LabNight))).all()
        assert (night.ref, night.day, night.status) == (ref, TODAY, "ok")
        assert await s.scalar(select(JobRun.key).where(JobRun.job == "lab.nightly")) == \
            TODAY.isoformat()


async def test_weekend_runs_only_with_crypto(env):
    sm, agent_id, tmp = env
    await strategy(sm, agent_id, 1)
    sat = TODAY + timedelta(days=3)
    seen = await with_cage(tmp, LabNightly(sm, clock=lambda: at(22, 41, sat), heartbeat_max_s=5,
                                           poll_s=0.05).tick())
    assert seen == []
    async with sm() as s:
        assert await s.scalar(select(func.count()).select_from(LabNight)) == 0


async def test_stores_last_day_signals(env):
    sm, agent_id, tmp = env
    ref = await strategy(sm, agent_id, 1)
    retired = await strategy(sm, agent_id, 2, "ritirata")
    await with_cage(tmp, LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=5,
                                    poll_s=0.05).tick())
    async with sm() as s:
        rows = {(r.ref, r.day, r.symbol): r.signal for r in await s.scalars(select(LabSignal))}
        nights = {n.ref: n.status for n in await s.scalars(select(LabNight))}
    assert rows == {(ref, TODAY, "AAA"): "buy", (ref, TODAY, "BBB"): "sell"}
    assert nights == {ref: "ok"} and retired not in nights
    assert await outbox(sm) == []
    assert [p for p in tmp.iterdir() if p.name != ".heartbeat"] == []  # the job folder is removed


async def test_code_error_is_one_message(env):
    sm, agent_id, tmp = env
    a = await strategy(sm, agent_id, 1)
    b = await strategy(sm, agent_id, 2)
    stop = asyncio.Event()

    async def broken_cage():
        while not stop.is_set():
            (tmp / ".heartbeat").touch()
            for job in tmp.iterdir():
                if (job / "READY").exists() and not (job / "DONE").exists():
                    (job / "result.json").write_text(json.dumps({"runs": {"full": {
                        "status": "error", "error": "ZeroDivisionError: division by zero",
                        "signals": None, "seconds": 0.01}}}))
                    (job / "DONE").touch()
            await asyncio.sleep(0.05)

    task = asyncio.create_task(broken_cage())
    try:
        await LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=5, poll_s=0.05).tick()
    finally:
        stop.set()
        await task
    async with sm() as s:
        nights = {n.ref: (n.status, n.message) for n in await s.scalars(select(LabNight))}
        assert await s.scalar(select(func.count()).select_from(LabSignal)) == 0
    assert {r: st for r, (st, _) in nights.items()} == {a: "errore", b: "errore"}
    assert "ZeroDivisionError" in nights[a][1]
    [msg] = await outbox(sm)
    assert f"• {a}:" in msg and f"• {b}:" in msg


async def test_cage_down_means_no_signals_and_one_alert(env):
    sm, agent_id, tmp = env
    refs = [await strategy(sm, agent_id, n) for n in (1, 2, 3)]
    started = clock.monotonic()
    await LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=0.5, wait_s=30,
                     poll_s=0.05).tick()
    assert clock.monotonic() - started < 10  # only the first job is waited for
    async with sm() as s:
        nights = {n.ref: n.status for n in await s.scalars(select(LabNight))}
        assert await s.scalar(select(func.count()).select_from(LabSignal)) == 0
    assert nights == dict.fromkeys(refs, "gabbia_ferma")
    [msg] = await outbox(sm)
    assert msg.startswith("🔴 Laboratorio: gabbia ferma, nessun segnale stanotte per 3 strategie")
    assert [p for p in tmp.iterdir() if p.name != ".heartbeat"] == []  # the unanswered job is not left for the cage


async def test_two_bad_nights_warn_the_ceo(env):
    sm, agent_id, _ = env
    a = await strategy(sm, agent_id, 1)
    b = await strategy(sm, agent_id, 2)
    async with sm() as s:
        s.add(LabNight(ref=a, day=TODAY - timedelta(days=1), status="errore", message="x"))
        s.add(LabNight(ref=b, day=TODAY - timedelta(days=1), status="ok"))
        await s.commit()
    await LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=0.3, poll_s=0.05).tick()
    async with sm() as s:
        acts = (await s.scalars(select(Activity).where(Activity.type == "lab.no_signals"))).all()
    [act] = acts
    assert act.level == "warning" and act.portfolio_id is None and act.agent_id is None
    assert act.summary == (f"{a} senza segnali da 2 giorni di borsa: decidi se chiudere le "
                           "posizioni")
    assert act.data["ref"] == a
    msgs = await outbox(sm)
    assert len(msgs) == 2  # the cage down, then the warning
    assert any(f"{a} senza segnali da 2 giorni di borsa" in m for m in msgs)
    assert not any(b in m for m in msgs if "2 giorni" in m)


async def test_a_slow_first_job_the_cage_took_is_not_a_cage_down(env):
    # 05/12: a big job can take longer than the first wait; the cage marks it STARTED when it takes it
    sm, agent_id, tmp = env
    await strategy(sm, agent_id, 1)
    stop, seen = asyncio.Event(), []

    async def slow_cage():
        while not stop.is_set():
            (tmp / ".heartbeat").touch()
            for job in tmp.iterdir():
                if (job / "READY").exists() and not (job / "STARTED").exists():
                    (job / "STARTED").touch()
                    await asyncio.sleep(1.0)  # longer than first_wait_s
                    seen.append(job.name)
                    runs = {"full": {"status": "ok", "error": None, "seconds": 1, "signals": {}}}
                    (job / "result.json").write_text(json.dumps({"runs": runs}))
                    (job / "DONE").touch()
            await asyncio.sleep(0.05)

    task = asyncio.create_task(slow_cage())
    try:
        await LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=5, wait_s=30,
                         poll_s=0.05).tick()
    finally:
        stop.set()
        await task
    async with sm() as s:
        assert [n.status for n in await s.scalars(select(LabNight))] == ["ok"]


async def test_a_busy_cage_is_not_a_cage_down(env):
    """I-5: the cage is busy with a long development job: it takes tonight's job late, but its
    heartbeat is fresh, so the night is not «gabbia ferma»; the nightly job is marked NIGHT."""
    sm, agent_id, tmp = env
    await strategy(sm, agent_id, 1)
    stop, marked = asyncio.Event(), []

    async def busy_cage():
        t0 = clock.monotonic()
        while not stop.is_set():
            (tmp / ".heartbeat").touch()
            if clock.monotonic() - t0 > 1.5:  # the development job is over
                for job in tmp.iterdir():
                    if (job / "READY").exists() and not (job / "DONE").exists():
                        marked.append((job / "NIGHT").exists())
                        (job / "STARTED").touch()
                        runs = {"full": {"status": "ok", "error": None, "seconds": 1,
                                         "signals": {}}}
                        (job / "result.json").write_text(json.dumps({"runs": runs}))
                        (job / "DONE").touch()
            await asyncio.sleep(0.05)

    task = asyncio.create_task(busy_cage())
    try:
        await LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=0.5, wait_s=30,
                         poll_s=0.05).tick()
    finally:
        stop.set()
        await task
    async with sm() as s:
        assert [n.status for n in await s.scalars(select(LabNight))] == ["ok"]
    assert marked == [True]


async def test_a_stale_heartbeat_is_a_cage_down_at_once(env):
    sm, agent_id, tmp = env
    await strategy(sm, agent_id, 1)
    beat = tmp / ".heartbeat"
    beat.touch()
    old = clock.time() - 3600
    import os
    os.utime(beat, (old, old))
    started = clock.monotonic()
    await LabNightly(sm, clock=lambda: at(22, 45), heartbeat_max_s=120, wait_s=30,
                     poll_s=0.05).tick()
    assert clock.monotonic() - started < 10
    async with sm() as s:
        assert [n.status for n in await s.scalars(select(LabNight))] == ["gabbia_ferma"]


async def test_a_missed_night_is_logged_the_next_day(env, caplog):
    """Review 15/12: the worker off from 22:40 to midnight loses the lab's night; it is never recovered (past days
    are not run), but no longer in silence: a WARNING the next day, once."""
    import logging

    from smtrading.jobs.runs import run_job_once

    sm, _agent_id, _tmp = env
    before = TODAY - timedelta(days=2)
    async with sm() as s:
        await run_job_once(s, "lab.nightly", before.isoformat())  # the job has run before
        await s.commit()
    job = LabNightly(sm, clock=lambda: at(10, 0), heartbeat_max_s=5, poll_s=0.05)
    with caplog.at_level(logging.WARNING, logger="smtrading.lab.nightly"):
        await job.tick()
        await job.tick()
    missed = [r.getMessage() for r in caplog.records if "not run" in r.getMessage()]
    assert len(missed) == 1 and (TODAY - timedelta(days=1)).isoformat() in missed[0]
