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

    # 15:00 reached at 15:20 (worker stopped): lost, nothing started
    clock["now"] = AT_1100 + timedelta(hours=4, minutes=20)
    assert await j.tick() == [(RM, "perso")]
    assert len([c for c in runner.calls if c[0] == RM]) == 2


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
