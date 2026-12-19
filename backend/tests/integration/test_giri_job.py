"""E19 «giri semplici»: the worker job on a real database. Switch off: nothing; the first fire of
the day always starts; a quiet hour is skipped with its reasons; a fact (kill switch, a signal)
starts it; missing signals start it («dubbio»); a Paperclip schedule trigger still on: Paperclip
starts it, SMTrading does not; a failed request is tried again with the same key; a fire reached
too late is `perso`; a fire is decided once."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.admin.routes_signals import CACHE_KEY, KEEP_S
from smtrading.agents import service as agents
from smtrading.common.db import make_engine
from smtrading.engine.quotesource import FakeMarketData
from smtrading.giri.job import GiriJob, idempotency_key
from smtrading.giri.models import Giro
from smtrading.giri.settings import SETTINGS_KEY
from smtrading.paperclip.client import PaperclipError
from smtrading.paperclip.config import PaperclipConfig
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import AppSetting
from smtrading.risk.settings import set_kill_switch

RM = "6a677712-b5a8-463e-a7f1-a51575b22db1"  # Sentinella rischio 09,11,13,...
PM_HOURLY = "c280b745-dfb9-4453-822f-f45444b37128"  # Sentinella portafogli :05 10-16
PM_MORNING = "51a1ce56-501a-45ae-aa18-59369ee49907"
# Wednesday 16/12/2026, Rome = UTC+1
AT_0900 = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
AT_0905 = datetime(2026, 12, 16, 8, 5, tzinfo=UTC)
AT_1005 = datetime(2026, 12, 16, 9, 5, tzinfo=UTC)
AT_1100 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)


class FakeRunner:
    def __init__(self, *, schedule_on=False, fail=0, get_fails=False):
        self.calls, self.gets = [], []
        self.schedule, self.fail, self.get_fails = schedule_on, fail, get_fails

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def schedule_on(self, routine_id):
        self.gets.append(routine_id)
        if self.get_fails:
            raise PaperclipError("timeout")
        return self.schedule

    async def run(self, routine_id, key, payload):
        if self.fail:
            self.fail -= 1
            raise PaperclipError("HTTP 502")
        self.calls.append((routine_id, key, payload))
        return f"run-{len(self.calls)}"


CFG = PaperclipConfig(base_url="http://pc", company_id="c", board_key="k", enabled=True)


@pytest.fixture
async def world(fresh_db, redis_url, monkeypatch):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        p = await create_portfolio(s, name="Reale", initial_cash=Decimal(1000))
        rm, _ = await agents.create_agent(s, "Risk Manager")
        pm, _ = await agents.create_agent(s, "Portfolio Manager")
        await agents.assign_portfolio(s, rm.id, p.id, "read")
        await agents.assign_portfolio(s, pm.id, p.id, "trade")
        s.add(AppSetting(key=SETTINGS_KEY, value={"on": True}))
        await s.commit()
    redis = Redis.from_url(redis_url)
    await redis.delete(CACHE_KEY)

    async def no_cfg(session):
        return CFG

    monkeypatch.setattr("smtrading.giri.job.load_config", no_cfg)
    yield sm, redis, p
    await redis.delete(CACHE_KEY)
    await redis.aclose()
    await engine.dispose()


def job(sm, redis, runner, now, only=None):
    clock = {"now": now}
    j = GiriJob(sm, redis, FakeMarketData(), runner_factory=lambda cfg, allowed: runner,
                clock=lambda: clock["now"])
    tick = j.tick

    async def filtered():  # the other agent's fires of these hours are not the test's
        return [x for x in await tick() if only is None or x[0] in only]

    j.tick = filtered
    return j, clock


async def rows(sm):
    async with sm() as s:
        return list(await s.scalars(select(Giro).order_by(Giro.fire_at, Giro.routine_id)))


async def test_switch_off_then_paperclip_trigger_on_then_unreadable_routine(world):
    sm, redis, _ = world
    async with sm() as s:
        (await s.get(AppSetting, SETTINGS_KEY)).value = {"on": False}
        await s.commit()
    runner = FakeRunner()
    j, _ = job(sm, redis, runner, AT_0900 + timedelta(seconds=30))
    assert await j.tick() == []
    assert runner.calls == [] and await rows(sm) == []

    async with sm() as s:  # on, but the Paperclip schedule trigger is still on: Paperclip starts it
        (await s.get(AppSetting, SETTINGS_KEY)).value = {"on": True}
        await s.commit()
    runner = FakeRunner(schedule_on=True)
    j, _ = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    assert await j.tick() == [(RM, "paperclip")]
    assert runner.gets == [RM] and runner.calls == []

    runner = FakeRunner(get_fails=True)  # the routine cannot be read: started anyway
    j, _ = job(sm, redis, runner, AT_1100 + timedelta(seconds=30), only={RM})
    async with sm() as s:
        await set_kill_switch(s, True)
        await s.commit()
    assert await j.tick() == [(RM, "partito")]

    # switched on at 13:10 (go-live): the 13:00 fire was Paperclip's, neither started nor «perso»
    async with sm() as s:
        (await s.get(AppSetting, SETTINGS_KEY)).value = {
            "on": True, "since": (AT_1100 + timedelta(hours=2, minutes=10)).isoformat()}
        await s.commit()
    runner = FakeRunner()
    j, _ = job(sm, redis, runner, AT_1100 + timedelta(hours=2, minutes=20), only={RM})
    assert await j.tick() == []
    assert runner.calls == [] and [g.fire_at for g in await rows(sm) if g.routine_id == RM] == [AT_0900, AT_1100]


async def test_rm_day(world):
    sm, redis, _ = world
    runner = FakeRunner(fail=1)
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    # 09:00, first of the day: started without the control; a failed request is tried again
    assert await j.tick() == [(RM, "errore")]
    [giro] = await rows(sm)
    assert giro.errore == "HTTP 502" and giro.tentativi == 1 and giro.perche == "primo_del_giorno"
    clock["now"] += timedelta(seconds=20)
    assert await j.tick() == [(RM, "partito")]
    [giro] = await rows(sm)
    assert (giro.esito, giro.tentativi, giro.run_id, giro.agente) == ("partito", 2, "run-1", "Risk Manager")
    [(rid, key, payload)] = runner.calls
    assert rid == RM and key == idempotency_key(RM, AT_0900)
    assert payload["smtrading_giro"]["perche"] == "primo_del_giorno"
    assert await j.tick() == []  # decided once

    # 11:00, nothing to decide: skipped with the reasons
    clock["now"] = AT_1100 + timedelta(seconds=20)
    assert await j.tick() == [(RM, "saltato")]
    giro = [g for g in await rows(sm) if g.routine_id == RM][-1]
    assert (giro.esito, giro.perche) == ("saltato", "niente")
    texts = " ".join(m["testo"] for m in giro.motivi)
    assert "limiti e margini a posto" in texts and "stop presenti" in texts
    assert giro.controlli["sezioni_fallite"] == [] and len([c for c in runner.calls if c[0] == RM]) == 1

    # 13:00, kill switch on: started, the reason in the wake payload
    async with sm() as s:
        await set_kill_switch(s, True)
        await s.commit()
    clock["now"] = AT_1100 + timedelta(hours=2, seconds=20)
    assert await j.tick() == [(RM, "partito")]
    giro = [g for g in await rows(sm) if g.routine_id == RM][-1]
    assert giro.perche == "controllo" and giro.motivi[0]["codice"] == "kill_switch"
    assert [c for c in runner.calls if c[0] == RM][-1][2]["smtrading_giro"]["motivi"] == ["kill switch attivo"]

    # 15:00 reached at 15:20 (worker stopped): recovered, through the control (kill switch still on)
    clock["now"] = AT_1100 + timedelta(hours=4, minutes=20)
    assert await j.tick() == [(RM, "partito")]
    giro = [g for g in await rows(sm) if g.routine_id == RM][-1]
    assert giro.perche == "controllo" and giro.motivi[0]["codice"] == "recupero"
    assert len([c for c in runner.calls if c[0] == RM]) == 3


async def test_rm_errore_past_late_is_left_and_a_crash_is_started(world):
    sm, redis, _ = world
    runner = FakeRunner(fail=99)
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    await j.tick()
    clock["now"] = AT_0900 + timedelta(minutes=16)
    assert await j.tick() == []
    assert [g.esito for g in await rows(sm) if g.routine_id == RM] == ["errore"]

    async with sm() as s:  # 11:00 claimed, then a crash before the request
        s.add(Giro(routine_id=RM, routine="Sentinella rischio (oraria)", agente="Risk Manager",
                   fire_at=AT_1100, esito="in_corso", motivi=[], controlli={},
                   deciso_at=AT_1100 + timedelta(seconds=5)))
        await s.commit()
    runner.fail = 0
    clock["now"] = AT_1100 + timedelta(minutes=1)
    assert await j.tick() == []  # not stale yet
    clock["now"] = AT_1100 + timedelta(minutes=5)
    assert await j.tick() == [(RM, "partito")]
    giro = [g for g in await rows(sm) if g.routine_id == RM][-1]
    assert giro.perche == "dubbio"


def _signals(pid, *, entry, as_of):
    sym = {"symbol": "AAPL", "last": "100", "indicator": "RSI 14", "value_closed": "28", "value_now": "27",
           "threshold": "30", "direction": "below", "distance": "-3", "triggered_closed": entry,
           "triggered_now": entry, "as_of": "2026-12-16T09:00:00+00:00", "position": None,
           "open_entry": False, "exit": None, "filters": []}
    return {"as_of": as_of.isoformat(), "portfolios": [{"portfolio_id": str(pid), "portfolio_name": "Reale",
            "strategies": [{"ref": "STR-001", "name": "Rimbalzo", "type": "rsi_reversion", "params": {},
                            "timeframe": "1d", "status": "ok", "intraday": False, "symbols": [sym]}]}]}


async def test_pm_day(world):
    sm, redis, p = world
    runner = FakeRunner()
    pm = {PM_MORNING, PM_HOURLY}
    j, clock = job(sm, redis, runner, AT_0905 + timedelta(seconds=10), only=pm)
    assert await j.tick() == [(PM_MORNING, "partito")]

    clock["now"] = AT_1005 + timedelta(seconds=10)  # no signals cached: in doubt, it starts
    assert await j.tick() == [(PM_HOURLY, "partito")]
    giro = (await rows(sm))[-1]
    assert giro.perche == "dubbio" and "segnali" in giro.controlli["sezioni_fallite"]

    # 11:05, fresh signals without an entry: skipped
    at = AT_1005 + timedelta(hours=1)
    await redis.set(CACHE_KEY, json.dumps(_signals(p.id, entry=False, as_of=at)), ex=KEEP_S)
    clock["now"] = at + timedelta(seconds=10)
    assert await j.tick() == [(PM_HOURLY, "saltato")]
    assert (await rows(sm))[-1].perche == "niente"

    # 12:05, an entry signal: started, the signal in the register
    at += timedelta(hours=1)
    await redis.set(CACHE_KEY, json.dumps(_signals(p.id, entry=True, as_of=at)), ex=KEEP_S)
    clock["now"] = at + timedelta(seconds=10)
    assert await j.tick() == [(PM_HOURLY, "partito")]
    giro = (await rows(sm))[-1]
    assert giro.motivi[0]["codice"] == "ingresso" and "AAPL" in giro.motivi[0]["testo"]
    assert giro.controlli["segnali_ingresso"] == [f"{p.id}:STR-001:AAPL"]

    # 13:05, signals of 12:05: too old, in doubt it starts
    clock["now"] = at + timedelta(hours=1, seconds=10)
    assert await j.tick() == [(PM_HOURLY, "partito")]
    assert (await rows(sm))[-1].perche == "dubbio"


# -- revisione 16/12: the cases where a run that had to start could be lost, or start twice ------

async def _ran_yesterday(sm):
    """Yesterday's last RM run started (production always has one: the control then runs)."""
    async with sm() as s:
        s.add(Giro(routine_id=RM, routine="Sentinella rischio (oraria)", agente="Risk Manager",
                   fire_at=AT_0900 - timedelta(hours=11), esito="partito", perche="controllo",
                   motivi=[], controlli={}))
        await s.commit()


async def test_review_first_fire_lost_the_next_fire_starts_as_the_first(world):
    """Worker stopped 08:50-10:35: the 09:00 first fire is `perso`; the agent has not run today,
    so the 11:00 fire starts without the control (the day's first run is never skipped)."""
    sm, redis, _ = world
    await _ran_yesterday(sm)
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(minutes=95), only={RM})
    assert await j.tick() == [(RM, "perso")]  # past the recovery window
    clock["now"] = AT_1100 + timedelta(seconds=20)
    assert await j.tick() == [(RM, "partito")]
    giro = [g for g in await rows(sm) if g.routine_id == RM][-1]
    assert giro.perche == "primo_del_giorno"


async def test_review_first_fire_failed_the_next_fire_starts_as_the_first(world):
    """Paperclip down 09:00-09:20: the 09:00 first fire ends `errore`; the 11:00 fire starts."""
    sm, redis, _ = world
    await _ran_yesterday(sm)
    runner = FakeRunner(fail=999)
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=5), only={RM})
    while clock["now"] < AT_0900 + timedelta(minutes=20):
        await j.tick()
        clock["now"] += timedelta(seconds=20)
    assert [g.esito for g in await rows(sm) if g.routine_id == RM][-1] == "errore"
    runner.fail = 0
    clock["now"] = AT_1100 + timedelta(seconds=20)
    assert await j.tick() == [(RM, "partito")]
    assert [g for g in await rows(sm) if g.routine_id == RM][-1].perche == "primo_del_giorno"


async def test_review_paperclip_down_three_minutes_the_run_still_starts(world):
    """Paperclip restarting for 3 minutes (a few minutes is usual for a restart): the fire is
    tried again while it is less than LATE old, not given up after 5 passes of 20 s."""
    sm, redis, _ = world
    runner = FakeRunner(fail=999)
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=5), only={RM})
    while clock["now"] < AT_0900 + timedelta(minutes=3):
        await j.tick()
        clock["now"] += timedelta(seconds=20)
    runner.fail = 0
    while clock["now"] < AT_0900 + timedelta(minutes=6):
        await j.tick()
        clock["now"] += timedelta(seconds=20)
    [giro] = [g for g in await rows(sm) if g.routine_id == RM]
    assert giro.esito == "partito"
    assert [c[1] for c in runner.calls if c[0] == RM] == [idempotency_key(RM, AT_0900)]


async def test_review_two_workers_start_a_fire_once(world):
    """Two job instances (a restart overlapping the old process): one decision, one start."""
    import asyncio

    sm, redis, _ = world
    runner = FakeRunner()
    j1, _ = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    j2, _ = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    await asyncio.gather(j1.tick(), j2.tick())
    assert len(runner.calls) == 1
    assert len([g for g in await rows(sm) if g.routine_id == RM]) == 1


async def test_review_a_slow_control_starts_the_run(world, monkeypatch):
    import asyncio

    sm, redis, _ = world
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    assert await j.tick() == [(RM, "partito")]

    async def slow(*a, **k):
        await asyncio.sleep(30)

    monkeypatch.setattr("smtrading.giri.controllo.read_facts", slow)
    j._control_timeout_s = 0.3
    clock["now"] = AT_1100 + timedelta(seconds=20)
    assert await j.tick() == [(RM, "partito")]
    giro = [g for g in await rows(sm) if g.routine_id == RM][-1]
    assert giro.perche == "dubbio" and "TimeoutError" in giro.motivi[0]["testo"]


async def test_review_a_strategy_not_evaluated_on_a_held_symbol_starts_the_pm(world):
    """The signals of a strategy with incomplete data are not given (get_active_signals counts it
    in `not_evaluated`): its exit on a held symbol cannot be seen, so the PM's run starts."""
    sm, redis, p = world
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0905 + timedelta(seconds=10), only={PM_MORNING, PM_HOURLY})
    assert await j.tick() == [(PM_MORNING, "partito")]
    at = AT_1005
    body = _signals(p.id, entry=False, as_of=at)
    strat = body["portfolios"][0]["strategies"][0]
    strat["status"] = "dati incompleti"
    strat["symbols"][0]["position"] = {"qty": "3"}
    await redis.set(CACHE_KEY, json.dumps(body), ex=KEEP_S)
    clock["now"] = at + timedelta(seconds=10)
    assert await j.tick() == [(PM_HOURLY, "partito")]
    assert (await rows(sm))[-1].perche == "dubbio"


async def test_review_failed_execution_is_not_a_run(world):
    """(6) The 09:00 run's Paperclip execution was cancelled: the run is `fallito`, not counted as
    done: the 11:00 fire starts as the day's first (events since yesterday are still unseen)."""
    sm, redis, _ = world
    await _ran_yesterday(sm)
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    assert await j.tick() == [(RM, "partito")]
    now = AT_1100 + timedelta(seconds=20)
    async with sm() as s:
        s.add(AppSetting(key="paperclip_cycles", value={
            "read_at": (now - timedelta(minutes=1)).isoformat(), "error": None, "routines": [],
            "executions": [{"routine_id": RM, "created_at": (AT_0900 + timedelta(seconds=40)).isoformat(),
                            "status": "cancelled", "closed_at": (AT_0900 + timedelta(minutes=2)).isoformat(),
                            "identifier": "SAN-9"}]}))
        await s.commit()
    clock["now"] = now
    assert await j.tick() == [(RM, "partito")]
    by_fire = {g.fire_at: g for g in await rows(sm) if g.routine_id == RM}
    assert by_fire[AT_0900].esito == "fallito"
    assert by_fire[AT_1100].perche == "primo_del_giorno"


async def test_review_recovery_after_a_worker_stop(world):
    """(7) Worker stopped 08:50-11:20: 09:00 (140 min) is `perso`, 11:00 (20 min) is recovered and,
    nothing having started today, starts as the first of the day."""
    sm, redis, _ = world
    await _ran_yesterday(sm)
    runner = FakeRunner()
    j, _ = job(sm, redis, runner, AT_1100 + timedelta(minutes=20), only={RM})
    assert sorted(await j.tick()) == [(RM, "partito"), (RM, "perso")]
    by_fire = {g.fire_at: g for g in await rows(sm) if g.routine_id == RM}
    assert by_fire[AT_0900].esito == "perso"
    assert by_fire[AT_1100].perche == "primo_del_giorno"
    assert "recupero" in [m["codice"] for m in by_fire[AT_1100].motivi]
    assert await j.tick() == []  # once


async def test_review_recovery_is_only_the_last_missed_fire(world):
    """Worker stopped 10:50-13:20 after a 09:00 run: 11:00 is `perso`, 13:00 is recovered through
    the control (quiet: skipped)."""
    sm, redis, _ = world
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    assert await j.tick() == [(RM, "partito")]
    clock["now"] = AT_1100 + timedelta(hours=2, minutes=20)
    assert sorted(await j.tick()) == [(RM, "perso"), (RM, "saltato")]
    by_fire = {g.fire_at: g for g in await rows(sm) if g.routine_id == RM}
    assert by_fire[AT_1100].esito == "perso" and by_fire[AT_1100 + timedelta(hours=2)].esito == "saltato"


async def test_review_always_start_times_are_a_setting(world):
    """(8) The «parte sempre» times are a list in the switch's setting (default RM 09:00, PM 09:05,
    15:35, 22:15: Matteo 16/12): with 13:00 in the RM's list, a quiet 13:00 starts."""
    sm, redis, _ = world
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0900 + timedelta(seconds=30), only={RM})
    assert await j.tick() == [(RM, "partito")]
    clock["now"] = AT_1100 + timedelta(seconds=20)
    assert await j.tick() == [(RM, "saltato")]
    async with sm() as s:
        (await s.get(AppSetting, SETTINGS_KEY)).value = {
            "on": True, "sempre": {"risk_manager": ["09:00", "13:00"], "portfolio_manager": ["09:05"]}}
        await s.commit()
    clock["now"] = AT_1100 + timedelta(hours=2, seconds=20)
    assert await j.tick() == [(RM, "partito")]
    assert [g for g in await rows(sm) if g.routine_id == RM][-1].perche == "orario_fisso"


async def test_pm_pre_close_runs_always_start_by_default(world):
    """Matteo 18/12: 17:05 «Pre-chiusura UE» and 21:05 «Pre-chiusura USA», where the PM buys and sells, start
    without the control (fresh quiet signals)."""
    sm, redis, p = world
    eu, usa = "acc489b5-25e0-4f8c-b35c-b8bf4498d132", "ea882e1e-02c1-4888-ab1a-fe4461cff212"
    j, clock = job(sm, redis, FakeRunner(), AT_0905 + timedelta(seconds=10), only={PM_MORNING, eu, usa})
    assert await j.tick() == [(PM_MORNING, "partito")]
    for at, rid in ((AT_0905 + timedelta(hours=8), eu), (AT_0905 + timedelta(hours=12), usa)):
        await redis.set(CACHE_KEY, json.dumps(_signals(p.id, entry=False, as_of=at)), ex=KEEP_S)
        clock["now"] = at + timedelta(seconds=10)
        assert (rid, "partito") in await j.tick(), at
        [giro] = [g for g in await rows(sm) if g.routine_id == rid and g.fire_at == at]
        assert giro.perche == "orario_fisso"


async def test_review_pm_1535_and_2215_always_start_by_default(world):
    """Matteo 16/12: the PM's 15:35 «Ciclo apertura USA» and 22:15 «Chiusura USA» start without the
    control, like the first of the day (fresh quiet signals: the hourly 15:05 is skipped)."""
    sm, redis, p = world
    pm_open, pm_close = "f08e0995-d944-4552-9649-6adc94d8090c", "2632a4d9-0cf5-4f65-8a4a-8277803e299d"
    runner = FakeRunner()
    j, clock = job(sm, redis, runner, AT_0905 + timedelta(seconds=10), only={PM_MORNING, PM_HOURLY, pm_open, pm_close})
    assert await j.tick() == [(PM_MORNING, "partito")]
    for at, rid, esito, perche in (
            (AT_0905 + timedelta(hours=6), PM_HOURLY, "saltato", "niente"),          # 15:05
            (AT_0905 + timedelta(hours=6, minutes=30), pm_open, "partito", "orario_fisso"),  # 15:35
            (AT_0905 + timedelta(hours=13, minutes=10), pm_close, "partito", "orario_fisso")):  # 22:15
        await redis.set(CACHE_KEY, json.dumps(_signals(p.id, entry=False, as_of=at)), ex=KEEP_S)
        clock["now"] = at + timedelta(seconds=10)
        assert (rid, esito) in await j.tick(), at  # (the hours between: `perso`, not the test's)
        [giro] = [g for g in await rows(sm) if g.routine_id == rid and g.fire_at == at]
        assert giro.perche == perche
