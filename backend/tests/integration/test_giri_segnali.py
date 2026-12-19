"""The PM's check runs and an entry signal already seen (owner 18/12/2026), through the worker job on a real
database: the same signal the next hour is skipped; it starts the run again when it is new."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import make_url, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine
from tests.conftest import run_migrations
from tests.integration.test_giri_job import (  # noqa: F401  (world: fixture)
    AT_0905,
    AT_1005,
    PM_HOURLY,
    PM_MORNING,
    FakeRunner,
    job,
    rows,
    world,
)

from smtrading.activity.mapping import ActivityDraft
from smtrading.activity.service import record_activity
from smtrading.admin.routes_signals import CACHE_KEY, KEEP_S
from smtrading.agents.models import Agent, McpAuditLog
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.giri import segnali
from smtrading.giri.models import Giro
from smtrading.giri.settings import SETTINGS_KEY
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.types import Bar
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.models import Position
from smtrading.risk.models import AppSetting, RiskProfile
from smtrading.storico import store

H = timedelta(hours=1)
S10 = timedelta(seconds=10)


@pytest.fixture(scope="module")
def migrated_once():
    return {}


@pytest.fixture
async def fresh_db(pg_url, migrated_once):
    """As the shared `fresh_db`, cloned from a database migrated once for this file."""
    admin = create_async_engine(make_url(pg_url).set(database="postgres"), isolation_level="AUTOCOMMIT")

    def url(db):
        return make_url(pg_url).set(database=db).render_as_string(hide_password=False)

    name = f"t_{uuid.uuid4().hex}"
    try:
        async with admin.connect() as conn:
            if "name" not in migrated_once:
                template = f"t_{uuid.uuid4().hex}"
                await conn.execute(text(f'CREATE DATABASE "{template}"'))
                run_migrations(url(template))
                migrated_once["name"] = template
            await conn.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{migrated_once["name"]}"'))
        yield url(name)
    finally:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin.dispose()


class Day:
    """The PM's day: `at(fire, ...)` caches the signals of that hour and runs the job's pass."""

    def __init__(self, sm, redis, p):
        self.sm, self.redis, self.p = sm, redis, p
        self.runner = FakeRunner()
        self.job, self.clock = job(sm, redis, self.runner, AT_0905 + S10, only={PM_MORNING, PM_HOURLY})
        self.executions = []

    async def executions_read(self, now):
        async with self.sm() as s:
            value = {"read_at": (now - timedelta(minutes=1)).isoformat(), "error": None, "routines": [],
                     "executions": self.executions}
            row = await s.get(AppSetting, "paperclip_cycles")
            if row is None:
                s.add(AppSetting(key="paperclip_cycles", value=value))
            else:
                row.value = value
            await s.commit()

    async def call(self, when, **over):
        """A get_active_signals of the PM in the register of the MCP calls."""
        async with self.sm() as s:
            pm = await s.scalar(select(Agent.id).where(Agent.name == "Portfolio Manager"))
            s.add(McpAuditLog(**{"agent_id": pm, "method": "get_active_signals", "params": {"portfolio_id": None},
                                 "outcome": "ok", "latency_ms": 9, "created_at": when, **over}))
            await s.commit()

    async def at(self, fire, symbols=None, *, status="done", read=True, call=True):
        symbols = {"AAPL": "100"} if symbols is None else symbols
        syms = [{"symbol": k, "last": v, "indicator": "RSI 14", "value_closed": "28", "value_now": "27",
                 "threshold": "30", "direction": "below", "distance": "-3", "triggered_closed": True,
                 "triggered_now": True, "as_of": fire.isoformat(), "position": None, "open_entry": False,
                 "exit": None, "filters": []} for k, v in symbols.items()]
        body = {"as_of": fire.isoformat(), "portfolios": [{
            "portfolio_id": str(self.p.id), "portfolio_name": "Reale", "strategies": [{
                "ref": "STR-001", "name": "Rimbalzo", "type": "rsi_reversion", "params": {}, "timeframe": "1d",
                "status": "ok", "intraday": False, "symbols": syms}]}]}
        await self.redis.set(CACHE_KEY, json.dumps(body), ex=KEEP_S)
        self.clock["now"] = fire + S10
        if read:
            await self.executions_read(self.clock["now"])
        [(rid, esito)] = [x for x in await self.job.tick() if x[1] != "perso"]
        if esito == "partito" and status:
            self.executions.append({"routine_id": rid, "created_at": (fire + 2 * S10).isoformat(), "status": status,
                                    "closed_at": (fire + 6 * S10).isoformat(), "identifier": "SAN-1"})
            if call:
                await self.call(fire + 3 * S10)
        return esito, (await rows(self.sm))[-1]


@pytest.fixture
async def day(world):  # noqa: F811
    sm, redis, p = world
    async with sm() as s:
        for sym in ("AAPL", "MSFT", "KO"):
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ", currency="USD"))
        await s.flush()
        # closes alternating 100 / 101 up to the day before: a deviation of about 1 %
        for sym in ("AAPL", "MSFT"):
            bars = [Bar(ts=datetime(2026, 12, 15, 5, tzinfo=UTC) - timedelta(days=i), open=Decimal(100),
                        high=Decimal(102), low=Decimal(99), close=Decimal(100 + i % 2), volume=Decimal(1))
                    for i in range(25)]
            await store.write_bars(s, "1d", store.bar_rows(sym, "alpaca", bars))
        s.add(Position(portfolio_id=p.id, symbol="KO", qty=Decimal(5), avg_price=Decimal(60)))
        await s.commit()
    d = Day(sm, redis, p)
    assert (await d.at(AT_0905))[0] == "partito"  # the first of the day, without the control
    return d


async def _first_seen(day):
    esito, g = await day.at(AT_1005)
    assert esito == "partito" and g.motivi[0]["codice"] == "ingresso"
    return g


async def test_same_signal_the_next_hours_is_skipped(day):
    g = await _first_seen(day)
    key = f"{day.p.id}:STR-001:AAPL"
    assert g.controlli["ingressi"] == {key: {"prezzo": "100"}}
    assert g.controlli["posti_occupati"] == {str(day.p.id): ["KO"]}
    for h in (1, 2):  # the skipped 11:05 is not a run that saw it: at 12:05 it is still the one of 10:05
        esito, g = await day.at(AT_1005 + h * H, {"AAPL": "100.5"})
        assert esito == "saltato" and g.perche == "niente"
        assert g.motivi[0]["codice"] == "ingresso_gia_visto"
        assert g.motivi[0]["testo"].startswith("segnale già visto alle 10:05: ") and "AAPL (STR-001)" in g.motivi[0]["testo"]


async def test_new_symbol_starts_and_names_only_the_new_one(day):
    await _first_seen(day)
    esito, g = await day.at(AT_1005 + H, {"AAPL": "100", "MSFT": "100"})
    assert esito == "partito" and "MSFT" in g.motivi[0]["testo"] and "AAPL" not in g.motivi[0]["testo"]
    esito, g = await day.at(AT_1005 + 2 * H, {"AAPL": "100", "MSFT": "100"})
    assert esito == "saltato"
    assert g.motivi[0]["testo"].startswith("segnale già visto alle 11:05")  # the run saw both


async def test_signal_gone_and_back_is_still_seen(day):
    await _first_seen(day)
    assert (await day.at(AT_1005 + H, {}))[0] == "saltato"
    assert (await day.at(AT_1005 + 2 * H))[0] == "saltato"


async def test_a_freed_place_makes_it_new(day):
    await _first_seen(day)
    async with day.sm() as s:
        await s.execute(update(Position).where(Position.symbol == "KO").values(qty=0))
        await s.commit()
    esito, g = await day.at(AT_1005 + H)
    assert esito == "partito" and [m["codice"] for m in g.motivi] == ["ingresso"]


async def test_a_cancelled_entry_frees_its_place(day):
    async with day.sm() as s:
        s.add(Order(portfolio_id=day.p.id, symbol="MSFT", side=OrderSide.buy, type=OrderType.limit, qty=Decimal(1),
                    limit_price=Decimal(100), status=OrderStatus.pending, role="entry"))
        await s.commit()
    _, g = await day.at(AT_1005)
    assert g.controlli["posti_occupati"] == {str(day.p.id): ["KO", "MSFT"]}
    async with day.sm() as s:
        await s.execute(update(Order).values(status=OrderStatus.canceled))
        await s.commit()
    esito, g = await day.at(AT_1005 + H)
    assert esito == "partito" and [m["codice"] for m in g.motivi] == ["ingresso"]


async def test_price_moved_more_than_a_deviation_since_the_pm_saw_it(day):
    await _first_seen(day)
    assert (await day.at(AT_1005 + H, {"AAPL": "100.9"}))[0] == "saltato"
    # 1.8 % from what the PM saw (100), though 0.9 % from the skipped run's price
    assert (await day.at(AT_1005 + 2 * H, {"AAPL": "101.8"}))[0] == "partito"
    assert (await day.at(AT_1005 + 3 * H, {"AAPL": "101.8"}))[0] == "saltato"  # seen at its new price


async def test_missing_price_or_deviation_starts(day):
    esito, _ = await day.at(AT_1005, {"AAPL": None, "KO2": "10"})
    assert esito == "partito"
    assert (await day.at(AT_1005 + H, {"AAPL": "100"}))[0] == "partito"  # no price then
    assert (await day.at(AT_1005 + 2 * H, {"AAPL": None}))[0] == "partito"  # no price now
    assert (await day.at(AT_1005 + 3 * H, {"KO2": "10"}))[0] == "partito"  # no daily bars


@pytest.mark.parametrize("esito", ["saltato", "fallito", "errore", "in_corso", "perso"])
async def test_a_run_not_done_saw_nothing(day, esito):
    await _first_seen(day)
    async with day.sm() as s:
        await s.execute(update(Giro).where(Giro.fire_at == AT_1005).values(esito=esito))
        await s.commit()
    if esito in ("errore", "in_corso"):  # out of the retry window at 11:05
        assert (await rows(day.sm))[-1].esito == esito
    assert (await day.at(AT_1005 + H))[0] == "partito"


async def test_a_run_paperclip_cancelled_or_never_created_saw_nothing(day):
    assert (await day.at(AT_1005, status="cancelled"))[0] == "partito"
    esito, _ = await day.at(AT_1005 + H, status=None)  # `fallito` at this pass: it starts
    assert esito == "partito"
    assert (await day.at(AT_1005 + 2 * H))[0] == "partito"  # 11:05 has no execution in Paperclip


async def test_executions_not_read_starts(day):
    await _first_seen(day)
    await day.executions_read(AT_1005 + timedelta(minutes=2))  # the 10:05 execution is in the copy
    assert (await day.at(AT_1005 + H, read=False))[0] == "partito"  # the copy is an hour old


async def test_a_new_day_starts(day):
    await _first_seen(day)
    tomorrow = timedelta(days=1)
    assert (await day.at(AT_0905 + tomorrow))[0] == "partito"
    esito, g = await day.at(AT_1005 + tomorrow)
    assert esito == "partito" and g.motivi[0]["codice"] == "ingresso"


async def test_a_row_without_the_new_fields_starts(day):
    g = await _first_seen(day)
    old = {k: v for k, v in g.controlli.items() if k in (
        "segnali_ingresso", "notizie", "segnali_del", "sezioni_fallite")}
    async with day.sm() as s:
        await s.execute(update(Giro).where(Giro.fire_at == AT_1005).values(controlli=old))
        await s.commit()
    assert (await day.at(AT_1005 + H))[0] == "partito"


async def test_an_exception_starts(day, monkeypatch):
    await _first_seen(day)

    def broken(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(segnali, "why_new", broken)
    esito, g = await day.at(AT_1005 + H)
    assert esito == "partito" and g.perche == "dubbio"
    assert [m["codice"] for m in g.motivi] == ["ingresso", "dubbio"]
    monkeypatch.setattr(segnali, "seen_in", broken)  # in the job, before the facts
    esito, g = await day.at(AT_1005 + 2 * H)
    assert esito == "partito" and g.perche == "dubbio"


async def test_same_signal_and_another_reason_starts(day):
    await _first_seen(day)
    async with day.sm() as s:
        s.add(Order(portfolio_id=day.p.id, symbol="MSFT", side=OrderSide.buy, type=OrderType.limit, qty=Decimal(1),
                    limit_price=Decimal(100), status=OrderStatus.pending, role="entry"))
        await s.commit()
    esito, g = await day.at(AT_1005 + H)
    assert esito == "partito" and [m["codice"] for m in g.motivi] == ["ingresso_in_attesa"]


async def test_switched_off_the_same_signal_starts_every_hour(day):
    await _first_seen(day)
    async with day.sm() as s:
        row = await s.scalar(select(AppSetting).where(AppSetting.key == SETTINGS_KEY))
        row.value = {**row.value, "solo_segnali_nuovi": False}
        await s.commit()
    esito, g = await day.at(AT_1005 + H)
    assert esito == "partito" and g.motivi[0]["codice"] == "ingresso"
    assert set(g.controlli) == {"segnali_ingresso", "notizie", "segnali_del", "sezioni_fallite"}


async def test_the_last_hour_before_an_early_close_starts(day):
    """24/12: New York closes at 19:00 Rome, so the PM's window to buy is the 18:05 run, not the 21:05 one:
    the signal seen at 16:05 starts it. On 23/12 (close at 22:00) the same 18:05 run is skipped."""
    async with day.sm() as s:
        bars = [Bar(ts=datetime(2026, 12, 16 + i, 5, tzinfo=UTC), open=Decimal(100), high=Decimal(102),
                    low=Decimal(99), close=Decimal(100 + i % 2), volume=Decimal(1)) for i in range(7)]
        await store.write_bars(s, "1d", store.bar_rows("AAPL", "alpaca", bars))
        await s.commit()
    for days, esito in ((7, "saltato"), (8, "partito")):
        morning = AT_0905 + timedelta(days=days)
        assert (await day.at(morning))[0] == "partito"
        assert (await day.at(morning + 7 * H))[0] == "partito"  # 16:05: seen
        got, g = await day.at(morning + 9 * H)  # 18:05
        assert got == esito, g.motivi
    assert [m["codice"] for m in g.motivi] == ["ingresso"]


@pytest.mark.parametrize("over", [
    None,  # a quick exit: get_snapshot only (17/12, 10:05 and 19:05)
    {"method": "get_snapshot"}, {"outcome": "TIMEOUT"}, {"agent_id": None},
    {"latency_ms": 7600},  # «computing»: an answer without signals
    {"params": {"portfolio_id": str(uuid.uuid4())}}, {"params": {}},
    {"created_at": AT_1005 + 7 * S10},  # after the run closed
])
async def test_a_run_that_did_not_read_the_signals_saw_nothing(day, over):
    assert (await day.at(AT_1005, call=False))[0] == "partito"
    if over is not None:
        await day.call(**{"when": AT_1005 + 3 * S10} | over)
    esito, g = await day.at(AT_1005 + H)
    assert esito == "partito" and [m["codice"] for m in g.motivi] == ["ingresso"]
    assert (await day.at(AT_1005 + 2 * H))[0] == "saltato"  # 11:05 read them


@pytest.mark.parametrize("status", ["todo", "in_progress", "in_review", "backlog"])
async def test_an_execution_not_done_saw_nothing(day, status):
    assert (await day.at(AT_1005, status=status))[0] == "partito"
    assert (await day.at(AT_1005 + H))[0] == "partito"


async def _activity(day, type_, data):
    async with day.sm() as s:
        row = record_activity(s, ActivityDraft(type_, "info", False, "x", data), portfolio_id=day.p.id, agent_id=None)
        row.ts = AT_1005 + timedelta(minutes=30)
        await s.commit()


@pytest.mark.parametrize("type_,data,esito", [
    ("cash.movement", {"category": "versamento", "amount": "500", "currency": "USD"}, "partito"),
    ("cash.movement", {"category": "non_spiegato", "amount": "500", "currency": "USD"}, "partito"),
    ("portfolio.cash", {"type": "deposit", "amount": "500", "currency": "EUR"}, "partito"),
    # ordinary movements: no run more
    ("cash.movement", {"category": "dividendo", "amount": "0.3", "currency": "USD"}, "saltato"),
    ("cash.movement", {"category": "interessi", "amount": "0.1", "currency": "USD"}, "saltato"),
    ("cash.movement", {"category": "prelievo", "amount": "-500", "currency": "USD"}, "saltato"),
    ("portfolio.cash", {"type": "withdrawal", "amount": "500", "currency": "EUR"}, "saltato"),
])
async def test_a_deposit_makes_the_waiting_signal_new(day, type_, data, esito):
    await _first_seen(day)
    await _activity(day, type_, data)
    got, g = await day.at(AT_1005 + H)
    assert got == esito, g.motivi
    assert (await day.at(AT_1005 + 2 * H))[0] == "saltato"  # told once


async def test_a_deposit_without_a_waiting_signal_starts_nothing(day):
    await _first_seen(day)
    await _activity(day, "cash.movement", {"category": "versamento", "amount": "500", "currency": "USD"})
    assert (await day.at(AT_1005 + H, {}))[0] == "saltato"


async def test_a_deposit_booked_later_without_an_event_makes_it_new(day):
    """A movement told when seen at the broker is booked from the panel later and told no more."""
    from smtrading.ledger.models import Journal, JournalType

    await _first_seen(day)
    async with day.sm() as s:
        j = await s.scalar(select(Journal).where(Journal.type == JournalType.DEPOSIT))
        await s.execute(text("ALTER TABLE journals DISABLE TRIGGER USER"))
        await s.execute(update(Journal).where(Journal.id == j.id).values(created_at=AT_1005 + timedelta(minutes=30)))
        await s.commit()
    assert (await day.at(AT_1005 + H))[0] == "partito"


async def test_the_end_of_reduce_only_makes_it_new(day):
    async def status(value):
        async with day.sm() as s:
            await s.execute(update(Portfolio).where(Portfolio.id == day.p.id).values(status=value))
            await s.commit()

    await status(PortfolioStatus.reduce_only)
    g = await _first_seen(day)
    assert g.controlli["acquisti"][str(day.p.id)]["stato"] == "reduce_only"
    assert (await day.at(AT_1005 + H))[0] == "saltato"
    await status(PortfolioStatus.active)
    assert (await day.at(AT_1005 + 2 * H))[0] == "partito"
    assert (await day.at(AT_1005 + 3 * H))[0] == "saltato"


async def test_a_limit_changed_in_the_portal_makes_it_new(day):
    async with day.sm() as s:
        profile = RiskProfile(name="Reale", max_position_pct=Decimal(20))
        s.add(profile)
        await s.flush()
        await s.execute(update(Portfolio).where(Portfolio.id == day.p.id).values(risk_profile_id=profile.id))
        await s.commit()
    await _first_seen(day)
    async with day.sm() as s:
        await s.execute(update(RiskProfile).values(max_position_pct=Decimal(33)))
        await s.commit()
    assert (await day.at(AT_1005 + H))[0] == "partito"
    async with day.sm() as s:
        await s.execute(update(RiskProfile).values(description="solo un testo"))
        await s.commit()
    assert (await day.at(AT_1005 + 2 * H))[0] == "saltato"
    async with day.sm() as s:
        await s.execute(update(Portfolio).where(Portfolio.id == day.p.id).values(leverage=Decimal(2)))
        await s.commit()
    assert (await day.at(AT_1005 + 3 * H))[0] == "partito"
