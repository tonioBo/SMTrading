"""«Fiume dei flussi» events: every source translated into a path, the portfolio filter,
the time cursor with its overlap, the limit, and the summary built on the same events.

Each test works in its own rolled-back transaction, at a time far from any committed row
(T), and passes `now` explicitly."""

import hashlib
import random
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from general_view import any_river  # noqa: F401  (the fixture)

from smtrading.agents.models import Agent, AgentPortfolio, McpAuditLog
from smtrading.autorules.tables import AutoRule, AutoTrade
from smtrading.brokers.models import BrokerLink
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType
from smtrading.flow.events import flow_events
from smtrading.flow.summary import flow_summary
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import Journal, JournalType
from smtrading.portfolios.models import Portfolio
from smtrading.telegram.models import TelegramOutbox

pytestmark = pytest.mark.usefixtures("any_river")  # owner 09/12: see general_view

T = datetime(2031, 3, 4, 15, 0, tzinfo=UTC)
S = timedelta(seconds=1)
TZ = "Europe/Rome"


def ids(events):
    return [e["id"] for e in events]


@pytest.fixture
async def agent(db_session):
    a = Agent(name=f"Flow {uuid.uuid4().hex[:8]}", token_prefix=uuid.uuid4().hex[:8],
              token_hash="x")
    db_session.add(a)
    await db_session.flush()
    return a


@pytest.fixture
async def symbol(db_session):
    sym = f"FL{uuid.uuid4().hex[:6].upper()}"
    db_session.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity,
                              market="US", currency="USD"))
    await db_session.flush()
    return sym


async def _portfolio(db_session, agent=None, *, in_totals=True, link=None):
    p = Portfolio(name=f"F-{uuid.uuid4().hex[:8]}", in_totals=in_totals,
                  broker_link_id=link.id if link else None)
    db_session.add(p)
    await db_session.flush()
    if agent is not None:
        db_session.add(AgentPortfolio(agent_id=agent.id, portfolio_id=p.id, permission="trade"))
        await db_session.flush()
    return p


async def _link(db_session, kind="alpaca_paper"):
    link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind=kind)
    db_session.add(link)
    await db_session.flush()
    return link


async def _mcp(db_session, agent, method="get_forecast", *, at=T, outcome="ok",
               latency=900, params=None):
    row = McpAuditLog(agent_id=agent.id if agent else None, method=method,
                      params=params if params is not None else {}, outcome=outcome,
                      latency_ms=latency, created_at=at)
    db_session.add(row)
    await db_session.flush()
    return row


async def _order(db_session, p, symbol, *, link=None, sent_at=None,
                 status=OrderStatus.new, updated_at=None, source="agent",
                 client_order_id=None):
    o = Order(portfolio_id=p.id, symbol=symbol, side=OrderSide.buy, type=OrderType.market,
              qty=D(1), status=status, broker_link_id=link.id if link else None,
              broker_sent_at=sent_at, source=source, client_order_id=client_order_id)
    if updated_at is not None:
        o.updated_at = updated_at
    db_session.add(o)
    await db_session.flush()
    return o


async def _fill(db_session, o, *, at, source="sim"):
    h = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    j = Journal(type=JournalType.TRADE, author_type="system", prev_hash=h,
                hash=hashlib.sha256(h.encode()).hexdigest())
    db_session.add(j)
    await db_session.flush()
    f = Fill(order_id=o.id, portfolio_id=o.portfolio_id, symbol=o.symbol, side=o.side,
             qty=D(1), price=D(100), fee_currency="USD", journal_id=j.id, created_at=at,
             source=source)
    db_session.add(f)
    await db_session.flush()
    return f


async def test_mcp_call_becomes_a_path(db_session, agent):
    row = await _mcp(db_session, agent, params={"symbol": "SPY", "horizon": 5})
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert len(events) == 1
    e = events[0]
    assert e["id"] == f"mcp:{row.id}" and e["kind"] == "mcp"
    assert e["who"] == f"agent:{agent.id}"
    assert e["path"] == [f"agent:{agent.id}", "pc", "mcp", "ng", "mcp", "pc"]
    assert e["hops"] == ["get_forecast"] * 3 + ["risposta"] * 2
    assert e["symbol"] == "SPY" and e["outcome"] == "ok" and e["latency_ms"] == 900
    assert e["ts"] == T - timedelta(milliseconds=900)
    assert set(e) == {"id", "ts", "kind", "who", "path", "hops", "outcome", "latency_ms",
                      "symbol"}
    assert "horizon" not in repr(e)


async def test_mcp_paths_by_destination(db_session, agent):
    a = f"agent:{agent.id}"
    await _mcp(db_session, agent, "place_order", at=T, params={"symbol": "AAPL"})
    await _mcp(db_session, agent, "send_telegram", at=T + S, params={"text": "segreto"})
    await _mcp(db_session, agent, "get_quote", at=T + 2 * S, params={"symbols": ["MSFT", "X"]})
    await _mcp(db_session, agent, "unknown_tool", at=T + 3 * S)
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    by_method = {e["hops"][0]: e for e in events}
    assert by_method["place_order"]["path"] == [a, "pc", "mcp", "eng", "mcp", "pc"]  # the engine answers
    assert by_method["send_telegram"]["path"] == [a, "pc", "mcp", "tg"]
    assert by_method["send_telegram"]["symbol"] is None
    assert "segreto" not in repr(events)
    assert by_method["get_quote"]["path"] == [a, "pc", "mcp", "px", "mcp", "pc"]
    assert by_method["get_quote"]["symbol"] == "MSFT"
    assert by_method["unknown_tool"]["path"] == [a, "pc", "mcp", "pc"]
    assert by_method["unknown_tool"]["hops"] == ["unknown_tool", "unknown_tool", "risposta"]
    for e in events:
        assert len(e["hops"]) == len(e["path"]) - 1


async def test_admin_rows_are_portal_actions_not_mcp_calls(db_session, agent):
    """A person's action in the portal (`admin:*`) starts at «Portale»: an order goes to the engine, a
    setting to the database; the TV's commands and the test message are drawn elsewhere, the command
    line not at all."""
    order = await _mcp(db_session, agent, "admin:order.place")
    notify = await _mcp(db_session, None, "admin:agent.notify", outcome="INVALID")
    await _mcp(db_session, None, "admin:tv.display")
    await _mcp(db_session, None, "admin:telegram.test")
    await _mcp(db_session, None, "admin:cli")
    await _mcp(db_session, None, "get_quote")  # no agent: not an agent's call
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert [(e["id"], e["kind"], e["path"], e["outcome"]) for e in events] == [
        (f"portal:{order.id}", "portal", ["portal", "eng"], "ok"),
        (f"portal:{notify.id}", "portal", ["portal", "db"], "error")]
    assert events[0]["hops"] == ["ordine dal portale"] and events[0]["who"] == "portal"


async def test_error_outcome_marks_the_event(db_session, agent):
    await _mcp(db_session, agent, "place_order", outcome="INVALID_ORDER")
    [e] = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert e["outcome"] == "error"


async def test_long_call_written_after_the_cursor_is_not_lost(db_session, agent):
    """A call started before the cursor's overlap but written after it still comes."""
    row = await _mcp(db_session, agent, "run_backtest", at=T + 60 * S, latency=50_000)
    events = await flow_events(db_session, after=T + 55 * S, limit=500, now=T + 62 * S)
    assert ids(events) == [f"mcp:{row.id}"]
    assert events[0]["ts"] == T + 10 * S


async def test_order_sent_then_filled_across_two_polls(db_session, agent, symbol):
    link = await _link(db_session)
    p = await _portfolio(db_session, agent, link=link)
    o = await _order(db_session, p, symbol, link=link, sent_at=T, status=OrderStatus.new)

    first = await flow_events(db_session, after=None, limit=500, now=T + 2 * S)
    assert ids(first) == [f"order:{o.id}:sent"]
    e = first[0]
    assert e["path"] == ["eng", "sync", "broker:alpaca_paper"]
    assert e["hops"] == ["invio", f"ordine {symbol}"]
    assert e["who"] == "eng" and e["kind"] == "order_sent" and e["symbol"] == symbol
    cursor = max(x["ts"] for x in first)

    f = await _fill(db_session, o, at=T + 120 * S, source="broker")
    o.status = OrderStatus.filled
    await db_session.flush()
    second = await flow_events(db_session, after=cursor, limit=500, now=T + 122 * S)
    assert len(ids(second)) == len(set(ids(second)))
    assert ids(second).count(f"fill:{f.id}") == 1
    fe = next(x for x in second if x["id"] == f"fill:{f.id}")
    assert fe["path"] == ["broker:alpaca_paper", "sync", "eng"]
    assert fe["hops"] == [f"eseguito {symbol}", "registrazione"]
    # the two polls together: each event once, in time order
    seen = {}
    for x in first + second:
        seen.setdefault(x["id"], x)
    assert list(seen) == [f"order:{o.id}:sent", f"fill:{f.id}"]

    third = await flow_events(db_session, after=T + 121 * S, limit=500, now=T + 130 * S)
    assert ids(third) == [f"fill:{f.id}"]  # the order is long past the overlap


async def test_hidden_portfolio_orders_are_hidden_but_agent_calls_show(db_session, agent,
                                                                       symbol):
    link = await _link(db_session)
    hidden = await _portfolio(db_session, None, in_totals=False, link=link)
    archived = await _portfolio(db_session, agent, link=link)
    archived.status = "archived"
    await db_session.flush()
    for p in (hidden, archived):
        o = await _order(db_session, p, symbol, link=link, sent_at=T)
        await _fill(db_session, o, at=T + S, source="broker")
        await _order(db_session, p, symbol, status=OrderStatus.rejected, updated_at=T + S)
    rule = AutoRule(portfolio_id=hidden.id, symbol=symbol, model="breakout")
    db_session.add(rule)
    await db_session.flush()
    db_session.add(AutoTrade(rule_id=rule.id, rule_version=1, portfolio_id=hidden.id,
                             symbol=symbol, trigger_key="k", trigger_at=T + S,
                             trigger_price=D(1), trigger_values={}, expected_price=D(1),
                             status="sent"))
    row = await _mcp(db_session, agent, "place_order", at=T + 2 * S,
                     params={"portfolio_id": str(hidden.id), "symbol": symbol})
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert ids(events) == [f"mcp:{row.id}"]


async def test_laboratorio_orders_show_though_out_of_the_totals(db_session, agent, symbol):
    """The Laboratorio (`lab`, out of the totals, not exported to Sestante) was drawn in the
    river until owner 09/12 (`any_river`: the mechanics of its paths still hold); now left
    out, see test_river_shows_only_the_real_accounts."""
    lab = await _portfolio(db_session, agent, in_totals=False)
    lab.lab = True
    await db_session.flush()
    o = await _order(db_session, lab, symbol)
    f = await _fill(db_session, o, at=T + S)
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500,
                                                    now=T + 5 * S)}
    assert events[f"fill:{f.id}"]["path"] == ["eng", "sim"]


async def test_river_shows_only_the_real_accounts(db_session, agent, symbol, monkeypatch):
    """Owner 09/12, «ora i conti da far apparire ovunque solo quelli reali»: the river
    (events, stories, «ordini oggi») draws only the real-money portfolios; a counted
    simulated portfolio and the Laboratorio are left out."""
    from smtrading.flow import events as flow_events_mod
    from smtrading.flow import story, summary
    from smtrading.flow.story import order_story
    from smtrading.portfolios import models

    monkeypatch.setattr(flow_events_mod, "river_portfolio_ids", models.river_portfolio_ids)
    monkeypatch.setattr(story, "river_portfolio_ids", models.river_portfolio_ids)
    monkeypatch.setattr(summary, "shown_portfolio_ids", models.shown_portfolio_ids)
    real_link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live",
                           live_state="dry_run")
    db_session.add(real_link)
    await db_session.flush()
    real = await _portfolio(db_session, agent, in_totals=False, link=real_link)
    counted = await _portfolio(db_session, agent)
    lab = await _portfolio(db_session, agent, in_totals=False)
    lab.lab = True
    await db_session.flush()
    orders = {p.id: await _order(db_session, p, symbol) for p in (real, counted, lab)}
    fills = {pid: await _fill(db_session, o, at=T + S) for pid, o in orders.items()}
    events = {e["id"] for e in await flow_events(db_session, after=None, limit=500,
                                                 now=T + 5 * S)}
    assert f"fill:{fills[real.id].id}" in events
    assert not {f"fill:{fills[counted.id].id}", f"fill:{fills[lab.id].id}"} & events
    assert await order_story(db_session, orders[real.id].id) is not None
    assert await order_story(db_session, orders[lab.id].id) is None
    for o in orders.values():
        o.created_at = T - 20 * S
    await db_session.flush()
    out = await flow_summary(db_session, window_min=1, now=T, tz=TZ)
    assert out["head"]["orders_today"] == 1


async def test_real_money_orders_show_though_out_of_the_totals(db_session, agent, symbol):
    """Owner 08/12: a real-money portfolio (out of the totals, not exported to Sestante)
    is drawn in the river like the others, and its orders count in «ordini oggi»."""
    link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live",
                      live_state="armed")
    db_session.add(link)
    await db_session.flush()
    real = await _portfolio(db_session, agent, in_totals=False, link=link)
    o = await _order(db_session, real, symbol, link=link, sent_at=T)
    f = await _fill(db_session, o, at=T + S, source="broker")
    events = {e["id"] for e in await flow_events(db_session, after=None, limit=500,
                                                 now=T + 5 * S)}
    assert {f"order:{o.id}:sent", f"fill:{f.id}"} <= events
    o.created_at = T - 20 * S
    await db_session.flush()
    out = await flow_summary(db_session, window_min=1, now=T, tz=TZ)
    assert out["head"]["orders_today"] == 1


async def test_rejections(db_session, agent, symbol):
    link = await _link(db_session, "etoro_demo")
    p = await _portfolio(db_session, agent, link=link)
    by_broker = await _order(db_session, p, symbol, link=link, sent_at=T,
                             status=OrderStatus.rejected, updated_at=T + S)
    by_engine = await _order(db_session, p, symbol, status=OrderStatus.rejected,
                             updated_at=T + 2 * S)
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500,
                                                    now=T + 5 * S)}
    e1 = events[f"order:{by_broker.id}:rejected"]
    assert e1["path"] == ["eng", "sync", "broker:etoro_demo"] and e1["outcome"] == "error"
    assert e1["ts"] == T + S and e1["kind"] == "order_rejected"
    e2 = events[f"order:{by_engine.id}:rejected"]
    assert e2["path"] == ["mcp", "eng"] and e2["hops"] == ["rifiutato"]
    assert e2["outcome"] == "error"
    assert f"order:{by_broker.id}:sent" in events
    assert f"order:{by_engine.id}:sent" not in events


async def test_telegram_agent_rows_not_counted_twice(db_session, agent):
    def row(source, status="sent", category="event"):
        return TelegramOutbox(source=source, category=category, level="info", text="t",
                              status=status, sent_at=T + S, created_at=T)
    mine = row("system")
    db_session.add_all([row(f"agent:{agent.id}", category="agent"), mine,
                        row("system", status="pending"), row("admin:x", category="test")])
    await db_session.flush()
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert len(events) == 2
    e = next(x for x in events if x["id"] == f"tg:{mine.id}")
    assert e["path"] == ["sorv", "tg"] and e["hops"] == ["avviso"] and e["who"] == "sorv"
    assert e["kind"] == "telegram" and e["ts"] == T + S


async def test_system_messages_start_at_the_node_that_sends_them(db_session):
    """The origin in `source` ("system:<origin>"): Sorveglianza, BrokerSync, Motore, Regole, Portale;
    the wake's messages are its wake events already (not drawn twice)."""
    rows = {o: TelegramOutbox(source=f"system:{o}", category="system", level="info", text="t",
                              status="sent", sent_at=T + S, created_at=T)
            for o in ("sorv", "sync", "eng", "rules", "portal", "wake")}
    db_session.add_all(rows.values())
    await db_session.flush()
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500, now=T + 5 * S)}
    for o in ("sorv", "sync", "eng", "rules", "portal"):
        assert events[f"tg:{rows[o].id}"]["path"] == [o, "tg"], o
    assert f"tg:{rows['wake'].id}" not in events


async def test_twins_recap_travels_twins_to_telegram(db_session):
    """The twins' evening recap (category «twins») is drawn Gemelli → Telegram."""
    from smtrading.twins.recap import CATEGORY
    row = TelegramOutbox(source="system", category=CATEGORY, level="info", text="t",
                         status="sent", sent_at=T + S, created_at=T)
    db_session.add(row)
    await db_session.flush()
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    e = next(x for x in events if x["id"] == f"tg:{row.id}")
    assert e["path"] == ["twins", "tg"] and e["who"] == "twins"
    assert e["hops"] == ["riepilogo serale dei gemelli"]


async def test_ricerca_and_laboratorio_messages_start_at_their_node(db_session):
    """The «Ricerca notturna»'s morning report from its node, the Laboratorio's nights from its cage (12/12)."""
    rows = {src: TelegramOutbox(source=src, category=cat, level="info", text="t", status="sent",
                                sent_at=T + S, created_at=T)
            for src, cat in (("system:ricerca", "ricerca"), ("system:lab", "system"))}
    db_session.add_all(rows.values())
    await db_session.flush()
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500, now=T + 5 * S)}
    assert events[f"tg:{rows['system:ricerca'].id}"]["path"] == ["ricerca", "tg"]
    assert events[f"tg:{rows['system:lab'].id}"]["path"] == ["gabbia", "tg"]


async def test_ricerca_nights_travel_history_to_database(db_session):
    """A night of the «Ricerca notturna», when it ended: Storico prezzi → Ricerca notturna → Database; one still
    running is not drawn."""
    from datetime import date

    from smtrading.ricerca.models import RicercaNotte
    done = RicercaNotte(notte=date(2031, 3, 3), stato="completata", fine=T + S, combinazioni=1200, candidate=2)
    broken = RicercaNotte(notte=date(2031, 3, 2), stato="interrotta", fine=T + 2 * S, combinazioni=40)
    running = RicercaNotte(notte=date(2031, 3, 4), stato="in_corso")
    db_session.add_all([done, broken, running])
    await db_session.flush()
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500, now=T + 5 * S)}
    e = events["ricerca:2031-03-03"]
    assert e["path"] == ["sp", "ricerca", "db"] and e["who"] == "ricerca" and e["outcome"] == "ok"
    assert e["hops"] == ["candele e commissioni", "notte: 1200 prove, 2 candidate"]
    assert events["ricerca:2031-03-02"]["outcome"] == "error"
    assert "ricerca:2031-03-04" not in events


async def test_day_wakes_travel_to_paperclip_or_telegram(db_session, symbol):
    """An intraday trigger of an exported portfolio: woken → Prezzi → Sveglia → Paperclip,
    a Telegram message → … → Telegram, a skipped one stops at the Sveglia; a hidden
    portfolio's triggers are left out."""
    from smtrading.intraday.models import CAPPED, FAILED, TELEGRAM, WOKEN, IntradayTrigger
    day = Portfolio(name=f"F-{uuid.uuid4().hex[:8]}", in_totals=False, neurograph_export=True)
    hidden = await _portfolio(db_session, in_totals=False)
    db_session.add(day)
    await db_session.flush()

    def trig(p, outcome, rule="entry", at=T + S):
        return IntradayTrigger(
            created_at=at, portfolio_id=p.id, strategy_ref="STR-1", strategy_name="rsi",
            symbol=symbol, rule=rule, timeframe="15m", bar_close=at - S, rule_text="rsi < 30",
            outcome=outcome)
    woken, tg = trig(day, WOKEN), trig(day, TELEGRAM, rule="exit")
    capped, failed, other = trig(day, CAPPED), trig(day, FAILED), trig(hidden, WOKEN)
    db_session.add_all([woken, tg, capped, failed, other])
    await db_session.flush()
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500,
                                                    now=T + 5 * S)}
    assert f"wake:{other.id}" not in events
    e = events[f"wake:{woken.id}"]
    assert e["path"] == ["px", "wake", "pc"] and e["who"] == "wake" and e["kind"] == "wake"
    assert e["hops"] == [f"segnale d'entrata {symbol}", "compito al Portfolio Manager"]
    assert e["outcome"] == "ok" and e["symbol"] == symbol and e["ts"] == T + S
    e = events[f"wake:{tg.id}"]
    assert e["path"] == ["px", "wake", "tg"]
    assert e["hops"] == [f"segnale d'uscita {symbol}", "messaggio senza agente"]
    e = events[f"wake:{capped.id}"]
    assert e["path"] == ["px", "wake"] and e["outcome"] == "ok"
    assert e["hops"] == [f"segnale d'entrata {symbol} (oltre il tetto di sveglie)"]
    e = events[f"wake:{failed.id}"]
    assert e["path"] == ["px", "wake", "pc"] and e["outcome"] == "error"


async def test_simulated_fill_goes_to_sim(db_session, agent, symbol):
    p = await _portfolio(db_session, agent)
    o = await _order(db_session, p, symbol, status=OrderStatus.filled)
    f = await _fill(db_session, o, at=T)
    events = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert ids(events) == [f"fill:{f.id}"]
    assert events[0]["path"] == ["eng", "sim"]
    assert events[0]["hops"] == [f"esecuzione simulata {symbol}"]


async def test_auto_trade_becomes_a_path(db_session, agent, symbol):
    p = await _portfolio(db_session, agent)
    rule = AutoRule(portfolio_id=p.id, symbol=symbol, model="breakout")
    db_session.add(rule)
    await db_session.flush()
    t = AutoTrade(rule_id=rule.id, rule_version=1, portfolio_id=p.id, symbol=symbol,
                  trigger_key="k1", trigger_at=T, trigger_price=D(1), trigger_values={},
                  expected_price=D(1), status="sent")
    db_session.add(t)
    await db_session.flush()
    [e] = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert e["id"] == f"auto:{t.id}" and e["who"] == "rules" and e["kind"] == "auto"
    assert e["path"] == ["px", "rules", "eng"] and e["hops"] == [f"scatto {symbol}", "entrata"]


async def test_limit_and_order(db_session, agent):
    rows = list(range(30))
    random.shuffle(rows)
    made = {}
    for i in rows:
        made[i] = await _mcp(db_session, agent, "get_quote", at=T + (20 + i) * S, latency=0)
    events = await flow_events(db_session, after=T + 30 * S, limit=10, now=T + 60 * S)
    # the cursor re-reads 10 s: rows after T + 20 s, the 10 oldest, sorted
    assert ids(events) == [f"mcp:{made[i].id}" for i in range(1, 11)]
    assert [e["ts"] for e in events] == sorted(e["ts"] for e in events)


async def test_nothing_after_now_nor_before_the_first_window(db_session, agent):
    await _mcp(db_session, agent, at=T - 16 * 60 * S, latency=0)
    await _mcp(db_session, agent, at=T + 10 * S, latency=0)
    assert await flow_events(db_session, after=None, limit=500, now=T) == []


async def test_summary(db_session, agent, symbol):
    a = f"agent:{agent.id}"
    await _mcp(db_session, agent, "get_quote", at=T - 50 * S, latency=100)
    await _mcp(db_session, agent, "get_quote", at=T - 40 * S, latency=300)
    await _mcp(db_session, agent, "place_order", at=T - 30 * S, latency=200,
               outcome="INVALID_ORDER")
    await _mcp(db_session, agent, "get_quote", at=T - 10 * 60 * S, latency=100)  # outside 1 min
    p = await _portfolio(db_session, agent)
    o = await _order(db_session, p, symbol, status=OrderStatus.filled)
    o.created_at = T - 20 * S
    await db_session.flush()
    await _fill(db_session, o, at=T - 20 * S)

    out = await flow_summary(db_session, window_min=1, now=T, tz=TZ)
    links = out["links"]
    assert links["pc|mcp"]["calls"] == 3 and links["pc|mcp"]["errors"] == 1
    assert links[f"{a}|pc"]["calls"] == 3
    assert links["mcp|px"] == {"calls": 2, "errors": 0,
                               "top_tools": [{"tool": "get_quote", "calls": 2}]}
    assert links["mcp|eng"]["errors"] == 1
    assert links["pc|mcp"]["top_tools"][0] == {"tool": "get_quote", "calls": 2}
    assert links["eng|sim"]["calls"] == 1
    assert out["nodes"]["mcp"] == 3.0 and out["nodes"]["sim"] == 1.0
    head = out["head"]
    assert head["calls_per_min"] == 3.0
    assert head["errors_window"] == 1
    assert head["mcp_latency_ms"] == 200
    assert head["orders_today"] == 1

    five = await flow_summary(db_session, window_min=5, now=T, tz=TZ)
    assert five["head"]["calls_per_min"] == 0.6


async def test_summary_empty(db_session):
    out = await flow_summary(db_session, window_min=15, now=T + 3650 * 86400 * S, tz=TZ)
    assert out["links"] == {} and out["nodes"] == {}
    assert out["head"]["calls_per_min"] == 0 and out["head"]["errors_window"] == 0
    assert out["head"]["mcp_latency_ms"] is None


async def test_rejection_origins(db_session, agent, symbol):
    link = await _link(db_session)
    p = await _portfolio(db_session, agent, link=link)
    auto = await _order(db_session, p, symbol, status=OrderStatus.rejected, updated_at=T,
                        source="system", client_order_id="smt-auto-0123456789ab-x")
    admin_linked = await _order(db_session, p, symbol, link=link, status=OrderStatus.rejected,
                                updated_at=T + S, source="admin")
    p2 = await _portfolio(db_session, agent)
    admin_local = await _order(db_session, p2, symbol, status=OrderStatus.rejected,
                               updated_at=T + 2 * S, source="admin")
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500,
                                                    now=T + 5 * S)}
    assert events[f"order:{auto.id}:rejected"]["path"] == ["rules", "eng"]
    assert events[f"order:{auto.id}:rejected"]["who"] == "rules"
    assert events[f"order:{admin_linked.id}:rejected"]["path"] == ["eng", "sync"]
    # no agent, no link: no true path to draw
    assert f"order:{admin_local.id}:rejected" not in events


async def test_symbol_is_capped(db_session, agent):
    await _mcp(db_session, agent, "get_quote", params={"symbol": "X" * 500})
    [e] = await flow_events(db_session, after=None, limit=500, now=T + 5 * S)
    assert e["symbol"] == "X" * 32
