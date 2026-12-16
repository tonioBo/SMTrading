"""The Laboratorio's trials (owner 12/12): one hidden 4.000 EUR portfolio per sperimentale lab strategy, opened and
ended from the lifecycle, run by SMTrading on the nightly signals with the backtester's rules."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from test_twins import AFTER_CLOSE, DAY, FALLING, OPEN_WED, SYM, _bars

from smtrading.activity.models import Decision
from smtrading.agents.models import Agent
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeMarketData
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.instruments.market_hours import set_closures
from smtrading.instruments.models import Instrument
from smtrading.lab import prove
from smtrading.lab.criteria import Criteria
from smtrading.lab.lifecycle import lab_lifecycle
from smtrading.lab.models import LabProva
from smtrading.portfolios.models import Portfolio, hidden_portfolio_ids
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed
from smtrading.twins.core import SOURCE, coid
from smtrading.twins.evaluate import LAB, Plan, evaluate

D = Decimal
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


async def _ceo(s):
    await run_seed(s)
    ceo = Agent(name="CEO", token_prefix=uuid.uuid4().hex[:8], token_hash="x")
    s.add(ceo)
    await s.flush()
    return ceo


async def _status(s, ceo, ref, status, at=None, declaration=True):
    from smtrading.lab.models import LabStrategy
    if declaration and status == "sperimentale" and await s.scalar(
            select(LabStrategy.id).where(LabStrategy.ref == ref)) is None:
        s.add(LabStrategy(ref=ref, code=f"# {ref}", sha256=uuid.uuid4().hex * 2, declaration={
            "universe": [SYM], "description": "una strategia di prova del laboratorio"}))
    s.add(Decision(agent_id=ceo.id, kind="strategy", summary=f"{ref} {status}",
                   details={"ref": ref, "status": status}, **({"created_at": at} if at else {})))
    await s.flush()


def _crit(stale=False) -> Criteria:
    return Criteria(trading_days=0, closed_trades=0, net_pnl_eur=D(0), max_drawdown_pct=D(0),
                    live_mean_per_trade=None, holdout_mean_per_trade=None, live_vs_holdout=None, stale=stale)


async def _pass(s, now=NOW, stale=()):
    states = await lab_lifecycle(s)
    return await prove.apri_e_chiudi(s, now, states, {r: _crit(r in stale) for r in states})


async def test_sperimentale_gets_a_hidden_portfolio(db_session):
    s = db_session
    ceo = await _ceo(s)
    await _status(s, ceo, "LAB-1", "sperimentale")
    lines = await _pass(s)
    [t] = list(await s.scalars(select(LabProva)))
    p = await s.get(Portfolio, t.portfolio_id)
    assert t.ref == "LAB-1" and t.finita_at is None and t.iniziata_at == NOW
    assert p.name == "Laboratorio · LAB-1" and p.base_currency == "EUR"
    from smtrading.engine.quotesource import FakeMarketData
    from smtrading.valuation.service import value_portfolio
    assert (await value_portfolio(s, FakeMarketData(), p.id)).equity_raw == D(4000)
    assert not p.in_totals and not p.neurograph_export and not p.lab and p.broker_link_id is None
    profile = await s.get(RiskProfile, p.risk_profile_id)
    assert "Moderato" in profile.name
    assert p.id in set(await s.scalars(hidden_portfolio_ids()))
    assert lines == ["LAB-1: prova aperta in «Laboratorio · LAB-1»"]
    assert await _pass(s) == []  # a second pass: nothing new
    assert len(list(await s.scalars(select(LabProva)))) == 1


@pytest.mark.parametrize("status", ["new", "ritirata", "respinta"])
async def test_trial_ends_when_the_status_changes(db_session, status):
    s = db_session
    ceo = await _ceo(s)
    await _status(s, ceo, "LAB-2", "sperimentale", NOW - timedelta(days=3))
    await _pass(s, NOW - timedelta(days=3))
    await _status(s, ceo, "LAB-2", status)
    lines = await _pass(s)
    [t] = list(await s.scalars(select(LabProva)))
    assert t.finita_at == NOW and t.motivo == status
    assert lines == [f"LAB-2: prova finita ({status})"]
    assert await prove.prova_aperta(s, "LAB-2") is None
    assert (await prove.ultima_prova(s, "LAB-2")).id == t.id


async def test_stale_ends_the_trial_and_does_not_reopen(db_session):
    s = db_session
    ceo = await _ceo(s)
    await _status(s, ceo, "LAB-3", "sperimentale", NOW - timedelta(days=90))
    await _pass(s, NOW - timedelta(days=90))
    assert await _pass(s, stale={"LAB-3"}) == ["LAB-3: prova finita (stallo)"]
    assert await _pass(s, NOW + timedelta(hours=1)) == []  # still the same sperimentale period: no new trial
    await _status(s, ceo, "LAB-3", "ritirata", NOW + timedelta(hours=2))
    await _status(s, ceo, "LAB-3", "sperimentale", NOW + timedelta(hours=3))
    assert await _pass(s, NOW + timedelta(hours=4)) == ["LAB-3: prova aperta in «Laboratorio · LAB-3 (2)»"]


async def test_over_cap_gets_no_trial(db_session):
    s = db_session
    ceo = await _ceo(s)
    for i in range(1, 7):
        await _status(s, ceo, f"LAB-{i}", "sperimentale", NOW - timedelta(minutes=10 - i))
    await _pass(s)
    refs = set(await s.scalars(select(LabProva.ref)))
    assert refs == {f"LAB-{i}" for i in range(1, 6)}
    assert len(await prove.portafogli_prova(s)) == 5


# -- LAB plans in the twins' engine ---------------------------------------------------------------------------------



@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


def _mkt() -> FakeMarketData:
    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote(SYM, D("174.9"), D("175.1"), D(175))
    qs.set_bars(SYM, _bars(FALLING))
    return qs


def _lab_plan(signal: str | None, stop=None) -> Plan:
    return Plan(ref="LAB-1", name="LAB-1", type=LAB, params={}, symbols=(SYM,),
                stored=((SYM, signal),) if signal else (), stop_pct=stop)


async def _trial_pf(s):
    await run_seed(s)
    return await create_portfolio(s, name=f"Laboratorio · {uuid.uuid4().hex[:6]}", initial_cash=D(4000))


async def _eval(s, qs, pf, plan):
    return await evaluate(s, qs, pf, pf, "NASDAQ", DAY, plans=[plan], bars={SYM: list(qs._bars[SYM])},
                          instruments={SYM: await s.get(Instrument, SYM)}, now=AFTER_CLOSE)


async def _orders(s, pf):
    return list(await s.scalars(select(Order).where(Order.portfolio_id == pf.id).order_by(Order.created_at)))


async def test_lab_plan_buys_on_its_stored_signal(db_session):
    s, qs = db_session, _mkt()
    pf = await _trial_pf(s)
    out = await _eval(s, qs, pf, _lab_plan("buy"))
    [o] = await _orders(s, pf)
    assert o.side == OrderSide.buy and o.type == OrderType.market and o.client_order_id.endswith(":LAB-1")
    assert o.source == SOURCE and out.entries


async def test_lab_plan_without_signal_holds(db_session):
    s, qs = db_session, _mkt()
    pf = await _trial_pf(s)
    await _eval(s, qs, pf, _lab_plan(None))
    assert await _orders(s, pf) == []


async def test_sell_signal_cancels_the_resting_stop_then_exits(db_session):
    s, qs = db_session, _mkt()
    pf = await _trial_pf(s)
    buy = await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=pf.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(5), source=SOURCE,
        client_order_id=coid(date(2026, 11, 24), "buy", SYM, "LAB-1")), now=OPEN_WED)
    assert buy.status == OrderStatus.filled
    stop = await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=pf.id, symbol=SYM, side=OrderSide.sell, type=OrderType.stop, qty=D(5), stop_price=D(150),
        source=SOURCE, client_order_id=coid(date(2026, 11, 24), "stop", SYM, "LAB-1")), now=OPEN_WED)
    out = await _eval(s, qs, pf, _lab_plan("sell", stop=D(10)))
    await s.refresh(stop)
    assert stop.status == OrderStatus.canceled
    sells = [o for o in await _orders(s, pf) if o.side == OrderSide.sell and o.type == OrderType.market]
    assert len(sells) == 1 and out.exits


# -- the job: night gate, stops, end of trial -----------------------------------------------------------------------

T0 = AFTER_CLOSE  # Wednesday 25/11 21:40 UTC, NASDAQ closed (21:00 UTC)


@pytest.fixture
async def sm(fresh_db):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from smtrading.common.db import make_engine
    engine = make_engine(fresh_db)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def _lab_world(s, *, stop=None):
    from smtrading.lab.models import LabStrategy
    ceo = await _ceo(s)
    s.add(LabStrategy(ref="LAB-1", code="# x", sha256="1" * 64, declaration={
        "universe": [SYM], "description": "una strategia di prova del laboratorio",
        "sets": ["bars_1d"], "macro_series": [], "warmup_days": 0, "stop_pct": stop}))
    await _status(s, ceo, "LAB-1", "sperimentale", T0 - timedelta(days=1))
    return ceo


def _job(sm, qs, now):
    from smtrading.lab.prove_job import LabProveJob
    return LabProveJob(sm, qs, None, clock=lambda: now)


async def _night(s, day, status="ok", signal=None, at=None, sig_day=None):
    from smtrading.lab.models import LabNight, LabSignal
    s.add(LabNight(ref="LAB-1", day=day, status=status, message=None))
    if signal:
        s.add(LabSignal(ref="LAB-1", day=sig_day or day, symbol=SYM, signal=signal, computed_at=at))
    await s.flush()


async def _trial(s):
    [t] = list(await s.scalars(select(LabProva)))
    return t


async def test_job_buys_on_the_nights_signal_once(sm):
    qs = _mkt()
    async with sm() as s:
        await _lab_world(s)
        await s.commit()
    await _job(sm, qs, T0).tick()  # opens the trial; the night of 25/11 not written: waits
    async with sm() as s:
        t = await _trial(s)
        assert await _orders(s, await s.get(Portfolio, t.portfolio_id)) == []
        await _night(s, DAY, signal="buy", at=T0 + timedelta(minutes=30))
        await s.commit()
    later = _job(sm, qs, T0 + timedelta(hours=1))
    await later.tick()
    await later.tick()
    async with sm() as s:
        from smtrading.risk.models import JobRun
        [o] = await _orders(s, await s.get(Portfolio, t.portfolio_id))
        assert o.side == OrderSide.buy and o.client_order_id.endswith(":LAB-1")
        mark = await s.scalar(select(JobRun.ran_at).where(JobRun.job == prove.JOB_SEGNALI))
        assert mark == T0 + timedelta(minutes=30)  # the newest signal consumed, stored with the evaluation


async def test_job_without_the_night_waits_then_holds(sm):
    from smtrading.risk.models import JobRun
    qs = _mkt()
    async with sm() as s:
        await _lab_world(s)
        await s.commit()
    await _job(sm, qs, T0).tick()
    await _job(sm, qs, T0 + timedelta(hours=8)).tick()  # within 12 h of the close: still waiting
    async with sm() as s:
        t = await _trial(s)
        assert await s.scalar(select(JobRun.key).where(JobRun.key.like(f"{t.portfolio_id}:%"))) is None
    await _job(sm, qs, T0 + timedelta(hours=11, minutes=30)).tick()  # 12 h after the close: evaluated, nothing
    async with sm() as s:
        assert await s.scalar(select(JobRun.key).where(JobRun.key.like(f"{t.portfolio_id}:%"))) is not None
        assert await _orders(s, await s.get(Portfolio, t.portfolio_id)) == []


async def test_job_night_in_error_holds(sm):
    qs = _mkt()
    async with sm() as s:
        await _lab_world(s)
        await s.commit()
    await _job(sm, qs, T0).tick()
    async with sm() as s:
        await _night(s, DAY, status="errore")
        await s.commit()
    await _job(sm, qs, T0 + timedelta(hours=1)).tick()
    async with sm() as s:
        t = await _trial(s)
        assert await _orders(s, await s.get(Portfolio, t.portfolio_id)) == []


async def test_signals_late_stored_are_not_lost(db_session):
    from smtrading.risk.models import JobRun
    from smtrading.twins.core import run_key
    s = db_session
    pid = uuid.uuid4()
    s.add(JobRun(job=prove.JOB_SEGNALI, key=run_key(pid, "NASDAQ", date(2026, 11, 24)),
                 ran_at=T0 - timedelta(hours=20)))
    await _night(s, DAY, signal="buy", at=T0 + timedelta(minutes=50), sig_day=date(2026, 11, 24))  # bar of 24/11
    got = await prove.segnali(s, "LAB-1", pid, "NASDAQ", DAY, T0 - timedelta(minutes=40), T0 + timedelta(hours=1),
                              since=T0 - timedelta(days=5))
    assert got.signals == {SYM: "buy"} and got.watermark == T0 + timedelta(minutes=50)
    s.add(JobRun(job=prove.JOB_SEGNALI, key=run_key(pid, "NASDAQ", DAY), ran_at=got.watermark))
    await s.flush()
    nxt = date(2026, 11, 26)
    assert await prove.segnali(s, "LAB-1", pid, "NASDAQ", nxt, T0 + timedelta(days=1),
                               T0 + timedelta(days=1, hours=2),
                               since=T0 - timedelta(days=5)) is None  # night of 26/11 not written
    await _night(s, nxt)
    got = await prove.segnali(s, "LAB-1", pid, "NASDAQ", nxt, T0 + timedelta(days=1),
                              T0 + timedelta(days=1, hours=2), since=T0 - timedelta(days=5))
    assert got.signals == {}  # the 24/11 signal already used


async def test_job_protects_a_filled_entry_with_the_declared_stop(sm):
    qs = _mkt()
    async with sm() as s:
        await _lab_world(s, stop="10")
        await s.commit()
    await _job(sm, qs, T0).tick()
    async with sm() as s:
        t = await _trial(s)
        o = await place_order(s, qs, PlaceOrderRequest(
            portfolio_id=t.portfolio_id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(5),
            source=SOURCE, client_order_id=coid(date(2026, 11, 24), "buy", SYM, "LAB-1")), now=OPEN_WED)
        assert o.status == OrderStatus.filled
        await s.commit()
    job = _job(sm, qs, T0 + timedelta(minutes=10))
    await job.tick()
    await job.tick()
    async with sm() as s:
        stops = [o for o in await _orders(s, await s.get(Portfolio, t.portfolio_id)) if o.type == OrderType.stop]
        assert len(stops) == 1 and stops[0].side == OrderSide.sell and stops[0].qty == D(5)
        from smtrading.instruments.models import Instrument
        from smtrading.positions.models import Position
        pos = await s.scalar(select(Position).where(Position.portfolio_id == t.portfolio_id))
        tick = (await s.get(Instrument, SYM)).tick_size
        want = (pos.avg_price * D("0.9") / tick).to_integral_value(rounding="ROUND_FLOOR") * tick
        assert stops[0].stop_price == want and want < pos.avg_price * D("0.9") + tick  # the fill × 0.90, tick down


async def test_job_ends_the_trial_closes_and_archives(sm):
    from smtrading.engine.execution import execute_fill
    from smtrading.portfolios.models import PortfolioStatus
    qs = _mkt()
    qs.set_quote("MSFT", D("399.9"), D("400"), D(400))
    async with sm() as s:
        ceo = await _lab_world(s)
        await s.commit()
    await _job(sm, qs, T0).tick()
    async with sm() as s:
        t = await _trial(s)
        o = await place_order(s, qs, PlaceOrderRequest(
            portfolio_id=t.portfolio_id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(5),
            source=SOURCE, client_order_id=coid(date(2026, 11, 24), "buy", SYM, "LAB-1")), now=OPEN_WED)
        waiting = await place_order(s, qs, PlaceOrderRequest(
            portfolio_id=t.portfolio_id, symbol="MSFT", side=OrderSide.buy, type=OrderType.market, qty=D(1),
            source=SOURCE, client_order_id=coid(DAY, "buy", "MSFT", "LAB-1")), now=T0)
        await _status(s, ceo, "LAB-1", "ritirata", T0 + timedelta(minutes=5))
        await s.commit()
    await _job(sm, qs, T0 + timedelta(minutes=10)).tick()
    async with sm() as s:
        t = await _trial(s)
        assert t.finita_at is not None and t.motivo == "ritirata"
        orders = await _orders(s, await s.get(Portfolio, t.portfolio_id))
        assert next(x for x in orders if x.id == waiting.id).status == OrderStatus.canceled
        [sell] = [x for x in orders if x.side == OrderSide.sell]
        await execute_fill(s, qs, sell.id, quote=(await qs.get_quotes([SYM]))[SYM])
        await s.commit()
    await _job(sm, qs, T0 + timedelta(minutes=20)).tick()
    async with sm() as s:
        t = await _trial(s)
        assert t.archiviata_at is not None
        assert (await s.get(Portfolio, t.portfolio_id)).status == PortfolioStatus.archived
    assert o.id is not None


# -- the criteria read the trial portfolio only ---------------------------------------------------------------------

async def test_criteria_of_a_sperimentale_read_its_trial_portfolio_only(db_session):
    from smtrading.lab.criteria import lab_criteria
    s, qs = db_session, _mkt()
    ceo = await _ceo(s)
    started = datetime.now(UTC) - timedelta(days=1)
    await _status(s, ceo, "LAB-1", "sperimentale", started - timedelta(days=40))
    await prove.apri_e_chiudi(s, started, await lab_lifecycle(s), {})
    t = await _trial(s)
    for side, coid_ in ((OrderSide.buy, coid(date(2026, 11, 24), "buy", SYM, "LAB-1")),
                        (OrderSide.sell, coid(date(2026, 11, 25), "sell", SYM, "LAB-1"))):
        await place_order(s, qs, PlaceOrderRequest(portfolio_id=t.portfolio_id, symbol=SYM, side=side,
                                                   type=OrderType.market, qty=D(2), source=SOURCE,
                                                   client_order_id=coid_), now=OPEN_WED)
    other = await create_portfolio(s, name=f"Altro {uuid.uuid4().hex[:6]}", initial_cash=D(10000))
    for side, coid_ in ((OrderSide.buy, "LAB-1"), (OrderSide.sell, "LAB-1-out")):
        await place_order(s, qs, PlaceOrderRequest(portfolio_id=other.id, symbol=SYM, side=side,
                                                   type=OrderType.market, qty=D(1), source="system",
                                                   client_order_id=coid_), now=OPEN_WED)
    states = await lab_lifecycle(s)
    c = (await lab_criteria(s, qs, {"LAB-1": states["LAB-1"]}, datetime.now(UTC).date()))["LAB-1"]
    assert c.closed_trades == 1  # the trial's round trip; the old trades elsewhere do not count
    assert c.trading_days <= 2  # the clock restarted at the trial's start


# -- what the page, the TV and get_lab_status show ------------------------------------------------------------------

async def test_page_tv_and_status_show_the_trials(db_session):
    from smtrading.admin.routes_lab import _prove
    from smtrading.lab.models import LabStrategy
    from smtrading.mcp.tools_lab import lab_views
    from smtrading.tv import lab_screen
    s, qs = db_session, _mkt()
    ceo = await _ceo(s)
    s.add(LabStrategy(ref="LAB-1", code="# x", sha256="2" * 64, declaration={
        "universe": [SYM], "description": "una strategia di prova del laboratorio"}))
    await _status(s, ceo, "LAB-1", "sperimentale", NOW - timedelta(days=2))
    await prove.apri_e_chiudi(s, NOW, await lab_lifecycle(s), {})
    t = await _trial(s)
    page = await _prove(s, qs, None)
    [item] = page["items"]
    assert item["ref"] == "LAB-1" and item["portfolio_id"] == t.portfolio_id and item["name"] == "Laboratorio · LAB-1"
    assert item["equity_eur"] == D(4000) and item["finita_at"] is None and isinstance(item["linea"], list)
    assert page["totale_eur"] == D(4000) and page["capitale_eur"] == D(4000) and page["aperte"] == 1
    views, _ = await lab_views(s, qs, None)
    [v] = [v for v in views if v["ref"] == "LAB-1"]
    assert v["trial"] == {"portfolio_id": t.portfolio_id, "name": "Laboratorio · LAB-1", "since": NOW,
                          "ended_at": None, "reason": None}
    lab_screen.clear_cache()
    tv = await lab_screen.lab_screen(s, None, qs, now=NOW)
    assert tv["prove"]["aperte"] == 1 and tv["prove"]["totale_eur"] == D(4000)
    assert tv["prove"]["items"][0]["ref"] == "LAB-1"


async def test_lab_plan_acts_without_the_days_bar(db_session):
    """A symbol whose bar of the day is missing still gets its stored signal: the exit needs no bar, the entry is
    sized at the quote."""
    s, qs = db_session, _mkt()
    pf = await _trial_pf(s)
    out = await evaluate(s, qs, pf, pf, "NASDAQ", DAY, plans=[_lab_plan("buy")], bars={},
                         instruments={SYM: await s.get(Instrument, SYM)}, now=AFTER_CLOSE)
    [o] = await _orders(s, pf)
    assert o.side == OrderSide.buy and out.entries


async def test_lab_plan_exits_without_the_days_bar(db_session):
    s, qs = db_session, _mkt()
    pf = await _trial_pf(s)
    await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=pf.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(5), source=SOURCE,
        client_order_id=coid(date(2026, 11, 24), "buy", SYM, "LAB-1")), now=OPEN_WED)
    out = await evaluate(s, qs, pf, pf, "NASDAQ", DAY, plans=[_lab_plan("sell")], bars={},
                         instruments={SYM: await s.get(Instrument, SYM)}, now=AFTER_CLOSE)
    assert out.exits and any(o.side == OrderSide.sell for o in await _orders(s, pf))


async def test_nightly_unchanged_signal_keeps_its_time(sm):
    from smtrading.lab.models import LabSignal
    from smtrading.lab.nightly import LabNightly
    night = LabNightly(sm)
    await night._store("LAB-1", DAY, "ok", None, {SYM: (DAY, "buy")})
    async with sm() as s:
        first = (await s.scalar(select(LabSignal))).computed_at
    await night._store("LAB-1", DAY + timedelta(days=1), "ok", None, {SYM: (DAY, "buy")})  # the same bar again
    async with sm() as s:
        assert (await s.scalar(select(LabSignal))).computed_at == first
    await night._store("LAB-1", DAY + timedelta(days=2), "ok", None, {SYM: (DAY, "sell")})
    async with sm() as s:
        row = await s.scalar(select(LabSignal))
        assert row.signal == "sell" and row.computed_at > first


async def test_no_trial_without_a_valid_declaration(db_session):
    s = db_session
    ceo = await _ceo(s)
    await _status(s, ceo, "LAB-8", "sperimentale", declaration=False)  # no LabStrategy row
    assert await prove.apri_e_chiudi(s, NOW, await lab_lifecycle(s), {}) == []


async def test_stop_is_reduce_only_and_replaced_after_a_cancel(db_session):
    from smtrading.engine.service import cancel_order
    s, qs = db_session, _mkt()
    pf = await _trial_pf(s)
    await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=pf.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(5), source=SOURCE,
        client_order_id=coid(date(2026, 11, 24), "buy", SYM, "LAB-1")), now=OPEN_WED)
    assert await prove.proteggi(s, qs, pf, "LAB-1", D(10), AFTER_CLOSE) == [SYM]
    [stop] = [o for o in await _orders(s, pf) if o.type == OrderType.stop]
    assert stop.reduce_only
    await cancel_order(s, stop.id, by=SOURCE)
    assert await prove.proteggi(s, qs, pf, "LAB-1", D(10), AFTER_CLOSE) == [SYM]  # same day: a new one
    assert len([o for o in await _orders(s, pf) if o.type == OrderType.stop]) == 2


async def test_river_draws_the_trial_orders_without_agents(db_session):
    from smtrading.flow import events
    from smtrading.flow.events import _lab_prove
    s, qs = db_session, _mkt()
    ceo = await _ceo(s)
    await _status(s, ceo, "LAB-1", "sperimentale", NOW - timedelta(days=1))
    await prove.apri_e_chiudi(s, NOW, await lab_lifecycle(s), {})
    t = await _trial(s)
    o = await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=t.portfolio_id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(2), source=SOURCE,
        client_order_id=coid(DAY, "buy", SYM, "LAB-1")), now=AFTER_CLOSE)
    since, until = o.created_at - timedelta(minutes=1), o.created_at + timedelta(minutes=1)
    [e] = await _lab_prove(s, since, until, 10)
    assert e["path"] == ["db", "prove", "eng"] and e["who"] == "prove" and e["kind"] == "lab_prova"
    assert e["hops"] == ["segnali notturni", f"ordine acquisto {SYM}"] and e["order_id"] == str(o.id)
    assert not hasattr(events, "_twins")  # 15/12: the twins' source of the river is gone, never drawn as a twin's
