"""«Gemelli senza agenti»: one hidden simulated twin per campaign portfolio runs the CEO's
approved strategies of its original with the backtester's rules (closed daily bars,
next-session orders through the order engine), idempotent per (twin, market, day); the
comparison original against twin; the twins stay out of the totals, the goals, the
summaries and the agents' reach (Review Focus 1-5 of the plan)."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from general_view import any_river, link_real_money  # noqa: F401  (any_river: the fixture)
from sqlalchemy import func, select

from smtrading.activity.models import Activity, Decision
from smtrading.agents import service as agents
from smtrading.agents.models import AgentPortfolio
from smtrading.campaigns.models import Campaign, CampaignPortfolio
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeMarketData
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.fees.models import FeeRule, FeeScope, FeeSide
from smtrading.instruments.market_hours import set_closures
from smtrading.instruments.models import Instrument
from smtrading.marketdata.types import Bar
from smtrading.portfolios.models import Portfolio, total_portfolio_ids
from smtrading.portfolios.service import create_portfolio, get_cash_balances
from smtrading.risk.models import EquitySnapshot, JobRun, SnapshotKind
from smtrading.seed import run_seed
from smtrading.signals.service import approved_strategies
from smtrading.twins.compare import NO_STRATEGY, comparison, weekly_line
from smtrading.twins.core import JOB, SOURCE, coid, run_key
from smtrading.twins.evaluate import cancel_stale_entries, evaluate, plans_for
from smtrading.twins.setup import setup_text, setup_twins

D = Decimal
SYM = "AAPL"  # NASDAQ, USD
DAY = date(2026, 11, 25)  # Wednesday
AFTER_CLOSE = datetime(2026, 11, 25, 21, 40, tzinfo=UTC)  # NASDAQ closed at 21:00 UTC
OPEN_WED = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)
START = date(2026, 11, 23)
RSI = {"period": 2, "buy_below": 10, "sell_above": 70}


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    from smtrading.common.config import get_settings
    for k, v in (("SMT_DATABASE_URL", "postgresql+asyncpg://unused/x"),
                 ("SMT_REDIS_URL", "redis://unused:6379/0"), ("SMT_MASTER_KEY", "k"),
                 ("SMT_ADMIN_EMAIL", "a@example.com"), ("SMT_ADMIN_PASSWORD", "p"),
                 ("SMT_TZ", "Europe/Rome")):
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def _bars(closes: list[int], last: date = DAY) -> list[Bar]:
    """Daily bars stamped 00:00 UTC on the weekdays up to `last`."""
    days: list[date] = []
    d = last
    while len(days) < len(closes):
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    return [Bar(datetime(x.year, x.month, x.day, tzinfo=UTC), D(c), D(c + 1), D(c - 1), D(c),
                D(1000)) for x, c in zip(days, closes, strict=True)]


FALLING = list(range(200, 170, -1))  # RSI(2) near 0: rsi_reversion buys
RISING = list(range(150, 180))  # RSI(2) 100: it sells


class Env:
    def __init__(self, session):
        self.s = session
        self.qs = FakeMarketData()
        self.qs.set_fx("EUR", "USD", D("1.25"))
        self.qs.set_quote(SYM, D("174.9"), D("175.1"), D(175))

    async def setup(self, *, strategy: bool = True):
        await run_seed(self.s)
        self.ceo, _ = await agents.create_agent(self.s, f"CEO {uuid.uuid4().hex[:6]}")
        self.original = await create_portfolio(
            self.s, name=f"Originale {uuid.uuid4().hex[:6]}", initial_cash=D(10000))
        self.s.add(FeeRule(name=f"{self.original.name} – Alpaca", scope=FeeScope.portfolio,
                           scope_ref=str(self.original.id), side=FeeSide.both, currency="EUR",
                           fixed=D(0), pct=D("0.05")))
        self.campaign = Campaign(name=f"Campagna {uuid.uuid4().hex[:6]}", start_date=START,
                                 end_date=date(2026, 12, 22), status="attiva")
        self.s.add(self.campaign)
        await self.s.flush()
        self.s.add(CampaignPortfolio(campaign_id=self.campaign.id,
                                     portfolio_id=self.original.id))
        self.snapshot(self.original, datetime(2026, 11, 22, 12, tzinfo=UTC), D(10000))
        self.snapshot(self.original, datetime(2026, 11, 25, 22, tzinfo=UTC), D(10150))
        await self.s.flush()
        if strategy:
            await self.decision("STR-T1", "approvata")
        [row] = await setup_twins(self.s, self.qs, now=AFTER_CLOSE)
        assert row["esito"] == "creato"
        self.twin = await self.s.scalar(
            select(Portfolio).where(Portfolio.twin_of_id == self.original.id))
        self.qs.set_bars(SYM, _bars(FALLING))

    def snapshot(self, p, ts, equity):
        self.s.add(EquitySnapshot(portfolio_id=p.id, ts=ts, kind=SnapshotKind.periodic,
                                  equity_eur=equity, cash_eur=equity, exposure_eur=D(0),
                                  margin_used_eur=D(0)))

    async def decision(self, ref, status, **over):
        details = {"ref": ref, "status": status, "strategy": "rsi_reversion",
                   "timeframe": "1d", "params": RSI, **over}
        self.s.add(Decision(agent_id=self.ceo.id, kind="strategy", summary=f"{ref} {status}",
                            details=details, symbols=[SYM], portfolio_id=self.original.id))
        await self.s.flush()

    async def plans(self):
        return plans_for(await approved_strategies(self.s), self.original.id)

    async def evaluate(self, now=AFTER_CLOSE, day=DAY, bars=True):
        plans, notes = await self.plans()
        instr = await self.s.get(Instrument, SYM)
        return await evaluate(self.s, self.qs, self.twin, self.original, "NASDAQ", day,
                              plans=plans, bars={SYM: _bars_of(self.qs)} if bars else {},
                              instruments={SYM: instr}, now=now, notes=notes)

    async def orders(self):
        return list(await self.s.scalars(
            select(Order).where(Order.portfolio_id == self.twin.id).order_by(Order.created_at)))

    async def hold(self, ref="STR-T1", day=date(2026, 11, 24)):
        """A filled entry of `ref` on the twin (placed while NASDAQ is open)."""
        req = PlaceOrderRequest(portfolio_id=self.twin.id, symbol=SYM, side=OrderSide.buy,
                                type=OrderType.market, qty=D(5), source=SOURCE,
                                client_order_id=coid(day, "buy", SYM, ref))
        o = await place_order(self.s, self.qs, req, now=OPEN_WED)
        assert o.status == OrderStatus.filled
        return o


def _bars_of(qs: FakeMarketData) -> list[Bar]:
    return list(qs._bars[SYM])


@pytest.fixture
async def env(db_session):
    e = Env(db_session)
    await e.setup()
    return e


# -- provisioning ------------------------------------------------------------------------


async def test_setup_creates_one_hidden_simulated_twin_per_campaign_portfolio(env):
    t, o = env.twin, env.original
    assert t.name == f"Gemello · {o.name}" and t.twin_of_id == o.id
    assert t.in_totals is False and t.neurograph_export is True and t.code is None
    assert t.broker_link_id is None  # the simulated broker
    assert (t.base_currency, t.risk_profile_id, t.slippage_bps) == (
        o.base_currency, o.risk_profile_id, o.slippage_bps)
    assert await get_cash_balances(env.s, t.id) == {"EUR": D(10000)}  # the original now
    assert await env.s.scalar(select(func.count()).select_from(AgentPortfolio).where(
        AgentPortfolio.portfolio_id == t.id)) == 0
    [fee] = (await env.s.scalars(select(FeeRule).where(
        FeeRule.scope_ref == str(t.id)))).all()
    assert fee.name == f"{t.name} – Alpaca" and fee.pct == D("0.05")
    # run again: nothing new, the line says so
    rows = await setup_twins(env.s, env.qs, now=AFTER_CLOSE)
    assert [r["esito"] for r in rows] == ["già presente"]
    assert await env.s.scalar(select(func.count()).select_from(Portfolio).where(
        Portfolio.twin_of_id == o.id)) == 1
    text = setup_text(rows)
    assert f"già presente: «{t.name}»" in text and "Gemelli creati: 0, già presenti: 1." in text
    created = setup_text([{"esito": "creato", "gemello": "G", "originale": "O",
                           "campagna": "C", "capitale": "10000.00", "valuta": "EUR",
                           "commissioni copiate": 1, "nota": None}])
    assert created.startswith("creato: «G» da «O» (C), capitale 10000.00 EUR")
    assert setup_text([]).startswith("Nessun portafoglio")


async def test_plans_take_only_the_originals_daily_supported_strategies(env):
    await env.decision("STR-15M", "approvata", timeframe="15m")
    await env.decision("STR-X", "approvata", strategy="pairs_magic")
    other = await create_portfolio(env.s, name=f"Altro {uuid.uuid4().hex[:6]}",
                                   initial_cash=D(100))
    env.s.add(Decision(agent_id=env.ceo.id, kind="strategy", summary="altrove",
                       details={"ref": "STR-ALT", "status": "approvata",
                                "strategy": "rsi_reversion", "timeframe": "1d",
                                "params": RSI}, symbols=[SYM], portfolio_id=other.id))
    await env.s.flush()
    plans, notes = await env.plans()
    assert [p.ref for p in plans] == ["STR-T1"]
    assert plans[0].params["buy_below"] == D(10)
    assert any("STR-15M" in n and "giornaliere" in n for n in notes)
    assert any("STR-X" in n and "non supportato" in n for n in notes)


# -- Review Focus 1: no duplicate orders for the same day ---------------------------------


async def test_buy_signal_queues_one_next_session_order(env):
    out = await env.evaluate()
    assert out is not None and len(out.entries) == 1, out.as_dict()
    [o] = await env.orders()
    assert o.status == OrderStatus.queued  # market closed: filled at the next open
    assert (o.side, o.type, o.source, o.reduce_only) == (
        OrderSide.buy, OrderType.market, SOURCE, False)
    assert o.client_order_id == coid(DAY, "buy", SYM, "STR-T1")
    assert o.agent_id is None and o.qty > 0
    # the backtester's size: the whole share (one strategy, one symbol) less the buffer,
    # at the close plus 5 bps, in USD at 1.25
    assert o.qty * D(171) * D("0.8") <= D(10000)
    assert o.qty * D(171) * D("0.8") > D(9000)
    # evaluated again (a restart mid-day): already claimed, nothing placed
    assert await env.evaluate() is None
    assert len(await env.orders()) == 1
    assert await env.s.get(JobRun, (JOB, run_key(env.twin.id, "NASDAQ", DAY))) is not None


# -- Review Focus 2: a revoked strategy closes at the next session, opens nothing ---------


async def test_revoked_strategy_closes_next_session_and_opens_nothing(env):
    await env.hold()
    await env.decision("STR-T1", "revocata")
    plans, _ = await env.plans()
    assert plans == []
    out = await env.evaluate()
    assert out.entries == [] and out.exits == [f"{SYM} (strategia non più approvata)"]
    sell = (await env.orders())[-1]
    assert (sell.side, sell.reduce_only, sell.status) == (
        OrderSide.sell, True, OrderStatus.queued)  # at the next open
    assert sell.client_order_id == coid(DAY, "sell", SYM, "STR-T1")
    assert len([o for o in await env.orders() if o.side == OrderSide.buy]) == 1
    # the next session's evaluation (the exit not filled yet): no second exit
    out = await env.evaluate(now=datetime(2026, 11, 27, 18, 40, tzinfo=UTC),
                             day=date(2026, 11, 27))
    assert out.exits == [] and out.entries == []
    assert len([o for o in await env.orders() if o.side == OrderSide.sell]) == 1


async def test_entry_waiting_for_the_open_is_canceled_when_the_strategy_is_suspended(env):
    await env.evaluate()
    [entry] = await env.orders()
    assert entry.status == OrderStatus.queued
    plans, _ = await env.plans()
    assert await cancel_stale_entries(env.s, env.twin, plans) == []  # still approved
    await env.decision("STR-T1", "sospesa")
    plans, _ = await env.plans()
    assert await cancel_stale_entries(env.s, env.twin, plans) == [SYM]
    await env.s.refresh(entry)
    assert entry.status == OrderStatus.canceled


async def test_sell_signal_exits_only_the_owning_strategy(env):
    await env.hold(ref="STR-T1")
    env.qs.set_bars(SYM, _bars(RISING))
    await env.decision("STR-T2", "approvata")  # same symbol, did not open it
    out = await env.evaluate()
    assert out.exits == [f"{SYM} (segnale d'uscita di STR-T1)"] and out.entries == []


async def test_held_position_is_kept_without_a_sell_signal(env):
    await env.hold()
    out = await env.evaluate()  # still falling: a buy signal, already in position
    assert out.exits == [] and out.entries == []


# -- Review Focus 4: no approved strategy, the twin stays in cash ------------------------


async def test_no_approved_strategy_stays_in_cash_and_the_comparison_says_so(db_session):
    e = Env(db_session)
    await e.setup(strategy=False)
    out = await e.evaluate()
    assert out.entries == [] and out.exits == [] and await e.orders() == []
    e.snapshot(e.twin, datetime(2026, 11, 25, 21, tzinfo=UTC), D(10000))
    e.snapshot(e.twin, datetime(2026, 11, 25, 22, tzinfo=UTC), D(10000))
    await db_session.flush()
    [row] = await comparison(db_session, [e.original], START,
                             datetime(2026, 11, 26, tzinfo=UTC))
    assert row["note"] == NO_STRATEGY and row["twin"]["strategies"] == []
    assert (row["start_eur"], row["value_eur"], row["change_pct"]) == (
        D("10000.00"), D("10150.00"), D("1.50"))
    assert (row["twin"]["value_eur"], row["twin"]["change_pct"]) == (D("10000.00"), D("0.00"))
    assert row["gap_pp"] == D("-1.50")
    assert row["since"] == row["twin"]["since"] == datetime(2026, 11, 25, 21, tzinfo=UTC)
    line = weekly_line(row)
    assert line == (f"{e.original.name} — agenti +1,50% · regole 0,00% (−1,50 punti)"
                    " dal 25/11 — senza strategie, in liquidità")


async def test_comparison_starts_both_from_the_twins_start(env):
    """The original's start is its value when the twin started (not the campaign start);
    the campaign change stays as context."""
    env.snapshot(env.original, datetime(2026, 11, 25, 20, tzinfo=UTC), D(10100))
    env.snapshot(env.twin, datetime(2026, 11, 25, 21, tzinfo=UTC), D(10100))
    env.snapshot(env.twin, datetime(2026, 11, 25, 22, 30, tzinfo=UTC), D(10201))
    await env.s.flush()
    [row] = await comparison(env.s, [env.original], START, datetime(2026, 11, 26, tzinfo=UTC))
    assert (row["start_eur"], row["change_pct"]) == (D("10100.00"), D("0.50"))
    assert row["since_campaign_pct"] == D("1.50")
    assert (row["twin"]["start_eur"], row["twin"]["change_pct"]) == (D("10100.00"), D("1.00"))
    assert row["gap_pp"] == D("0.50")


async def test_comparison_without_a_twin(db_session):
    await run_seed(db_session)
    p = await create_portfolio(db_session, name=f"Solo {uuid.uuid4().hex[:6]}",
                               initial_cash=D(1))
    [row] = await comparison(db_session, [p], START, AFTER_CLOSE)
    assert row["twin"] is None and row["note"] == "Gemello non ancora creato."
    assert weekly_line(row).endswith("regole: gemello assente")


# -- Review Focus 5: never in the totals, goals, summaries, agents' tools -----------------


async def test_twin_is_outside_totals_summaries_and_agents(env):
    from smtrading.mcp.runtime import ToolCtx
    from smtrading.mcp.tools_portfolio import _list_portfolios
    from smtrading.telegram.summaries import build_summary
    from smtrading.telegram.weekly_report import _ids
    from smtrading.tv.display import _chart_body

    await env.hold()
    ids = set(await env.s.scalars(total_portfolio_ids()))
    assert env.original.id in ids and env.twin.id not in ids
    # the agents: a CEO linked to the original never lists the twin
    await agents.assign_portfolio(env.s, env.ceo.id, env.original.id, "trade")
    listed = await _list_portfolios(ToolCtx(env.s, env.ceo.id, env.qs, None, env.qs))
    assert [p["id"] for p in listed] == [env.original.id]
    # the daily summary: the twin's fill is not an executed order of the day
    parts = await build_summary(env.s, "daily", OPEN_WED + timedelta(minutes=5), tz="UTC")
    text = "\n".join(t for t, _ in parts)
    assert env.twin.name not in text
    # the weekly report: neither in the totals nor on the page of those left out
    inside, outside, real = await _ids(env.s)
    assert env.twin.id not in inside + outside + real
    # the TV chart: the total and the portfolio list leave it out, it is only the twin of
    # its original (owner 09/12: the chart lists the real-money portfolios only)
    await link_real_money(env.s, env.original.id)
    body = await _chart_body(env.s, datetime(2026, 11, 26, 9, tzinfo=UTC))
    assert str(env.twin.id) not in [p["id"] for p in body["portfolios"]]
    [mine] = [p for p in body["portfolios"] if p["id"] == str(env.original.id)]
    assert mine["twin"]["id"] == str(env.twin.id)
    assert len(mine["twin"]["values"]) == len(body["days"])


async def test_twin_rows_skip_telegram_protection_and_leak_checks(env):
    from smtrading.positions.protection import find_problems
    from smtrading.telegram.planner import _of_twins

    await env.hold()
    rows = list(await env.s.scalars(select(Activity).where(
        Activity.portfolio_id == env.twin.id)))
    assert rows  # the engine wrote its usual rows (never in the agents' feed)
    assert await _of_twins(env.s, rows) == {a.id for a in rows if a.level != "critical"}
    findings, _ = await find_problems(env.s, OPEN_WED + timedelta(hours=1),
                                      ZoneInfo("Europe/Rome"))
    assert all(f.position.portfolio_id != env.twin.id for f in findings)


@pytest.mark.usefixtures("any_river")
async def test_neurograph_export_and_flow_events_tag_the_twin(env):
    """The river's mechanics on the simulated twin (owner 09/12, the river draws the
    real-money portfolios only: see general_view.any_river)."""
    from smtrading.flow.events import collect_events
    from smtrading.neurograph.export import build_rows

    await env.evaluate()
    [o] = await env.orders()
    rows = [r for r in await build_rows(env.s, "ordini", o.created_at.astimezone(
        ZoneInfo("Europe/Rome")).date()) if r["id"] == str(o.id)]
    assert [(r["ambito"], r["origine"], r["broker"], r["gemello_di"]) for r in rows] == [
        ("gemello_senza_agenti", "gemello", "simulato", env.original.name)]

    await env.hold()
    from smtrading.engine.models import Fill
    fill_ts = await env.s.scalar(select(Fill.created_at).where(
        Fill.portfolio_id == env.twin.id))
    fills = [r for r in await build_rows(env.s, "esecuzioni", fill_ts.astimezone(
        ZoneInfo("Europe/Rome")).date()) if r["portafoglio"] == env.twin.name]
    assert fills and all(r["gemello_di"] == env.original.name for r in fills)
    events = await collect_events(env.s, since=o.created_at - timedelta(seconds=1),
                                  until=o.created_at + timedelta(seconds=1), limit=50)
    [ev] = [x for x in events if x["id"] == f"twin:{o.id}"]
    assert ev["path"] == ["db", "twins", "eng"] and ev["who"] == "twins"
    assert ev["hops"] == ["strategie approvate", f"ordine acquisto {SYM}"]
    assert ev["order_id"] == str(o.id) and ev["kind"] == "twin"


async def test_weekly_report_lines_agents_against_rules(env):
    from smtrading.telegram.weekly_report import agents_vs_rules, caption

    env.snapshot(env.twin, datetime(2026, 11, 24, 12, tzinfo=UTC), D(10000))
    env.snapshot(env.twin, datetime(2026, 11, 25, 22, tzinfo=UTC), D(9990))
    await env.s.flush()
    lines = await agents_vs_rules(env.s, datetime(2026, 11, 27, 21, tzinfo=UTC))
    assert f"{env.original.name} — agenti +1,50% · regole −0,10% (−1,60 punti) dal 24/11" in lines
    text = caption({"total": {"change_eur": D(1), "return_pct": D("0.1")},
                    "from": date(2026, 11, 23), "to": date(2026, 11, 27),
                    "weekly_goal": None, "agent_costs": {"cost_usd": D(1)},
                    "agents_vs_rules": lines})
    assert "Agenti contro regole (dalla partenza di ogni gemello" in text
    assert text.endswith(lines[-1])


async def test_setup_names_around_an_archived_twin(db_session):
    """An archived portfolio already named «Gemello · X»: the new twin is «… (2)»."""
    from smtrading.portfolios.models import PortfolioStatus
    e = Env(db_session)
    await run_seed(db_session)
    e.ceo, _ = await agents.create_agent(db_session, f"CEO {uuid.uuid4().hex[:6]}")
    original = await create_portfolio(db_session, name=f"Orig {uuid.uuid4().hex[:6]}",
                                      initial_cash=D(500))
    db_session.add(Portfolio(name=f"Gemello · {original.name}", twin_of_id=original.id,
                             status=PortfolioStatus.archived, in_totals=False))
    c = Campaign(name=f"C {uuid.uuid4().hex[:6]}", start_date=START,
                 end_date=date(2026, 12, 22), status="attiva")
    db_session.add(c)
    await db_session.flush()
    db_session.add(CampaignPortfolio(campaign_id=c.id, portfolio_id=original.id))
    await db_session.flush()
    [row] = await setup_twins(db_session, e.qs, now=AFTER_CLOSE)
    assert row["esito"] == "creato" and row["gemello"] == f"Gemello · {original.name} (2)"
    assert row["capitale"] == "500.00"


async def test_structural_guards_refuse_a_twin(env):
    """A twin never gets a broker link (the live TOTP flow goes through the same
    function), never an agent."""
    from smtrading.brokers.models import BrokerLink
    from smtrading.brokers.service import link_portfolio
    from smtrading.common.config import get_settings
    from smtrading.common.crypto import encrypt_json
    from smtrading.common.errors import SMTError

    link = BrokerLink(name=f"prova {uuid.uuid4().hex[:6]}", kind="alpaca_paper",
                      config_encrypted=encrypt_json({}, get_settings().master_key))
    env.s.add(link)
    await env.s.flush()
    with pytest.raises(SMTError) as e:
        await link_portfolio(env.s, env.twin.id, link.id)
    assert e.value.code == "FORBIDDEN" and "broker simulato" in e.value.message
    with pytest.raises(SMTError) as e:
        await agents.assign_portfolio(env.s, env.ceo.id, env.twin.id, "read")
    assert e.value.code == "FORBIDDEN" and "nessun agente" in e.value.message


async def test_stale_positions_close_for_the_next_session_on_every_pass(env):
    """A revoked strategy's position: queued at once for the next open while the market
    is closed (one exit per local day), left to the close's evaluation while it is open."""
    from smtrading.twins.evaluate import close_stale_positions

    await env.hold()
    await env.decision("STR-T1", "revocata")
    plans, _ = await env.plans()
    assert await close_stale_positions(env.s, env.qs, env.twin, plans, OPEN_WED) == []
    night = datetime(2026, 11, 26, 2, tzinfo=UTC)  # 21:00 in New York, Wednesday
    assert await close_stale_positions(env.s, env.qs, env.twin, plans, night) == [SYM]
    sell = (await env.orders())[-1]
    assert (sell.side, sell.status, sell.reduce_only) == (
        OrderSide.sell, OrderStatus.queued, True)
    assert sell.client_order_id == coid(DAY, "sell", SYM, "STR-T1")
    assert await close_stale_positions(env.s, env.qs, env.twin, plans, night) == []
    out = await env.evaluate(now=datetime(2026, 11, 27, 18, 40, tzinfo=UTC),
                             day=date(2026, 11, 27))
    assert out.exits == []  # already on its way


def test_a_skipped_day_signal_is_replayed():
    """The last buy or sell since the last evaluated day counts (a one-bar exit of a
    skipped day is not lost); a plain evaluation reads the last bar only."""
    from smtrading.backtest import strategies as bt
    from smtrading.twins.evaluate import Plan, signal

    plan = Plan("STR-R", "r", "rsi_reversion", bt.validate_params("rsi_reversion", RSI),
                (SYM,))
    closes = [*range(150, 180), 170, 171]  # RSI 100 (sell) two bars ago, then neither
    bars = _bars(closes)
    sigs = bt.signals(bars, "rsi_reversion", plan.params)
    assert sigs[-3] == "sell" and sigs[-1] == "hold" and sigs[-2] == "hold"
    assert signal(plan, bars) == "hold"
    assert signal(plan, bars, since=3) == "sell"
