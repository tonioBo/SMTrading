"""Activity feed (written in the transaction of the fact), decisions log, feed queries."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import ClassVar

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.mapping import ActivityDraft
from smtrading.activity.models import Activity, ActivityLevel, Decision
from smtrading.activity.service import (
    ACTIVITY_KEYS,
    list_decisions,
    list_feed,
    log_decision,
    record_activity,
)
from smtrading.agents.service import assign_portfolio, create_agent, unassign_portfolio
from smtrading.brokers import registry
from smtrading.brokers.base import BrokerAdapter
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.service import create_link, link_portfolio
from smtrading.brokers.sync import reconcile, reconcile_all
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.execution import execute_fill
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import PlaceOrderRequest, place_order, set_kill_switch_and_cancel
from smtrading.events import discard_post_commit, notify, queue_event
from smtrading.portfolios.models import PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.seed import run_seed
from smtrading.telegram.models import TelegramOutbox

D = Decimal
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday: NASDAQ open


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("199.90"), D("200.00"), D("199.95"))
    return q


@pytest.fixture
async def seeded(db_session):
    await run_seed(db_session)


async def _portfolio(session, cash=0):
    return await create_portfolio(
        session, name=f"A-{uuid.uuid4().hex[:8]}", initial_cash=D(cash),
    )


async def _rows(session, **where) -> list[Activity]:
    stmt = select(Activity).order_by(Activity.id)
    for k, v in where.items():
        stmt = stmt.where(getattr(Activity, k) == v)
    await session.flush()
    return list(await session.scalars(stmt))


async def _settle(session) -> None:
    """Move every activity row out of the feed's settle window."""
    await session.flush()
    await session.execute(text("update activity set ts = now() - interval '4 seconds'"))


# -- recording ---------------------------------------------------------------------


async def test_place_and_fill_records_accepted_and_filled(db_session, seeded, qs):
    p = await _portfolio(db_session, cash=100000)
    order = await place_order(db_session, qs, PlaceOrderRequest(
        portfolio_id=p.id, symbol="AAPL", side=OrderSide.buy, type=OrderType.limit,
        qty=D(10), limit_price=D("195.00"),
    ), now=OPEN)
    assert order.status != OrderStatus.filled
    qs.set_quote("AAPL", D("194.00"), D("194.50"), None)
    quote = (await qs.get_quotes(["AAPL"]))["AAPL"]
    await execute_fill(db_session, qs, order.id, quote=quote)

    rows = [r for r in await _rows(db_session, portfolio_id=p.id) if r.type.startswith("order.")]
    assert [(r.type, r.level, r.telegram) for r in rows] == [
        ("order.accepted", "info", None),
        ("order.filled", "executed", "pending"),
    ]
    assert rows[1].data["order_id"] == str(order.id)
    assert rows[1].summary.startswith("Ordine eseguito: buy 10 AAPL a ")
    cash = await _rows(db_session, portfolio_id=p.id, type="portfolio.cash")
    assert [r.summary for r in cash] == ["Deposito di 100000 EUR"]


async def test_rollback_drops_activity(db_session):
    pid = (await _portfolio(db_session, cash=100)).id
    await db_session.commit()  # the savepoint: the portfolio stays
    assert len(await _rows(db_session, portfolio_id=pid)) == 1  # the initial deposit
    queue_event(db_session, "portfolio.cash", {
        "portfolio_id": pid, "type": "deposit", "amount": D(5), "currency": "EUR",
    })
    await db_session.rollback()
    discard_post_commit(db_session)
    assert len(await _rows(db_session, portfolio_id=pid)) == 1


async def test_reject_via_notify_and_event_deduped(db_session):
    p = await _portfolio(db_session)
    oid = uuid.uuid4()
    await notify(db_session, portfolio_id=p.id, kind="order.rejected", payload={
        "order_id": oid, "symbol": "AAPL", "code": "X", "message": "no",
    })
    queue_event(db_session, "order.rejected", {
        "order_id": oid, "portfolio_id": p.id, "agent_id": None, "symbol": "AAPL",
    })
    rows = await _rows(db_session, type="order.rejected", portfolio_id=p.id)
    assert len(rows) == 1
    assert (rows[0].level, rows[0].telegram) == ("warning", "pending")
    assert rows[0].summary == "Ordine rifiutato: AAPL: no"
    # another order is another fact
    queue_event(db_session, "order.rejected", {
        "order_id": uuid.uuid4(), "portfolio_id": p.id, "symbol": "AAPL",
    })
    assert len(await _rows(db_session, type="order.rejected", portfolio_id=p.id)) == 2


async def test_invalid_agent_id_is_dropped(db_session):
    p = await _portfolio(db_session)
    agent, _ = await create_agent(db_session, f"ag-{uuid.uuid4().hex[:6]}")
    await notify(db_session, portfolio_id=p.id, kind="price_alert", agent_id=str(agent.id),
                 payload={"symbol": "AAPL"})
    queue_event(db_session, "order.canceled", {
        "order_id": uuid.uuid4(), "portfolio_id": p.id, "agent_id": "not-a-uuid",
        "symbol": "AAPL",
    })
    alert = (await _rows(db_session, type="price_alert", portfolio_id=p.id))[0]
    canceled = (await _rows(db_session, type="order.canceled", portfolio_id=p.id))[0]
    assert alert.agent_id == agent.id and canceled.agent_id is None


async def test_kill_switch_records_critical_pending(db_session, seeded):
    await set_kill_switch_and_cancel(db_session, True, cancel_open=True)
    await set_kill_switch_and_cancel(db_session, False, cancel_open=False)
    rows = (await _rows(db_session, type="kill_switch"))[-2:]
    assert [(r.level, r.telegram, r.portfolio_id) for r in rows] == [
        ("critical", "pending", None), ("warning", "pending", None),
    ]
    assert rows[0].summary.startswith("Kill switch attivato (")


# -- reconciliation ------------------------------------------------------------------


@registry.register
class _ReconcileAdapter(BrokerAdapter):
    kind: ClassVar[str] = "fake_activity_test"
    positions: ClassVar[dict] = {}

    async def get_positions(self):
        return dict(self.positions)


@pytest.fixture
async def maker(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await s.commit()
    _ReconcileAdapter.positions = {}
    yield sm
    _ReconcileAdapter.positions = {}
    await engine.dispose()


async def _linked(maker, n=1, *, agent=True):
    """`n` portfolios on one fake link, each assigned to an agent (`agent=False`: the
    owner's alone, no agent can access them)."""
    async with maker() as s:
        pids = [(await _portfolio(s)).id for _ in range(n)]
        link = await create_link(s, f"L-{uuid.uuid4().hex[:6]}", "fake_activity_test", {})
        for pid in pids:
            await link_portfolio(s, pid, link.id)
        if agent:
            a, _ = await create_agent(s, f"rec-{uuid.uuid4().hex[:6]}")
            for pid in pids:
                await assign_portfolio(s, a.id, pid, "read")
        await s.commit()
    return pids, link.id


async def _diff_rows(maker) -> list[Activity]:
    async with maker() as s:
        return await _rows(s, type="broker.reconciliation_diff")


async def test_reconcile_diff_records_activity(maker):
    (pid,), link_id = await _linked(maker)
    assert [r.ok for r in await reconcile(maker, link_id, None)] == [True]
    assert await _diff_rows(maker) == []
    _ReconcileAdapter.positions = {"AAPL": D(5)}
    assert [r.ok for r in await reconcile(maker, link_id, None)] == [False]
    rows = await _diff_rows(maker)
    assert len(rows) == 1
    r = rows[0]
    assert (r.level, r.telegram, r.portfolio_id, r.agent_id) == (
        "warning", "pending", pid, None)
    assert r.summary == "Riconciliazione broker con 1 differenza"
    assert r.data == {"broker_link_id": str(link_id),
                      "diffs": [{"symbol": "AAPL", "ours": "0", "broker": "5"}]}


async def test_reconcile_repeat_not_direct_change_direct(maker):
    (pid,), link_id = await _linked(maker)
    _ReconcileAdapter.positions = {"AAPL": D(5)}
    await reconcile(maker, link_id, None)
    await reconcile(maker, link_id, None)  # same differences: recorded, not sent
    _ReconcileAdapter.positions = {"AAPL": D(5), "MSFT": D(1)}
    await reconcile(maker, link_id, None)  # changed: sent
    _ReconcileAdapter.positions = {}
    await reconcile(maker, link_id, None)  # fixed: nothing to record
    _ReconcileAdapter.positions = {"AAPL": D(5), "MSFT": D(1)}
    await reconcile(maker, link_id, None)  # back after an ok one: sent again
    rows = await _diff_rows(maker)
    assert [(r.telegram, r.summary) for r in rows] == [
        ("pending", "Riconciliazione broker con 1 differenza"),
        (None, "Riconciliazione broker con 1 differenza"),
        ("pending", "Riconciliazione broker con 2 differenze"),
        ("pending", "Riconciliazione broker con 2 differenze"),
    ]
    assert {r.portfolio_id for r in rows} == {pid}


async def test_periodic_reconcile_all_is_never_sent_to_telegram(maker):
    """The old paper job (every 5 min) records its differences and keeps the link status,
    but the owner's alerts come only from the reconciliation job (smtrading.reconciliation)."""
    (pid,), link_id = await _linked(maker)
    _ReconcileAdapter.positions = {"AAPL": D(5)}
    assert await reconcile_all(maker, None) == 1
    _ReconcileAdapter.positions = {"AAPL": D(5), "MSFT": D(1)}
    assert await reconcile_all(maker, None) == 1  # changed: still not sent
    rows = await _diff_rows(maker)
    assert [(r.telegram, r.summary, r.portfolio_id) for r in rows] == [
        (None, "Riconciliazione broker con 1 differenza", pid),
        (None, "Riconciliazione broker con 2 differenze", pid)]
    async with maker() as s:
        link = await s.get(BrokerLink, link_id)
        assert (link.status, link.last_error) == ("ok", None)


async def _owner_texts(maker) -> list[str]:
    async with maker() as s:
        return list(await s.scalars(
            select(TelegramOutbox.text).where(TelegramOutbox.text.like("%Riconciliazione broker —%"))
            .order_by(TelegramOutbox.id)))


@pytest.mark.parametrize("periodic", [False, True])
async def test_reconcile_of_a_portfolio_no_agent_can_access_tells_only_the_owner(
        maker, periodic):
    """The owner's test portfolio: no broker.reconciliation_diff row (no agent may ever
    see it), a changed difference on Telegram instead (also from the periodic job)."""
    _, link_id = await _linked(maker, agent=False)

    async def run():
        if periodic:
            await reconcile_all(maker, None)
        else:
            await reconcile(maker, link_id, None)

    _ReconcileAdapter.positions = {"AAPL": D(5)}
    await run()
    await run()  # the same difference: told once
    _ReconcileAdapter.positions = {"AAPL": D(5), "MSFT": D(1)}
    await run()
    assert await _diff_rows(maker) == []
    texts = await _owner_texts(maker)
    assert len(texts) == 2
    assert "1 differenza (AAPL: nostra 0, broker 5)" in texts[0]
    assert "nessun agente ha accesso a questo portafoglio" in texts[0]
    assert "2 differenze" in texts[1]


async def test_reconcile_compares_each_portfolio_with_its_previous(maker):
    pids, link_id = await _linked(maker, 2)
    _ReconcileAdapter.positions = {"AAPL": D(5)}
    await reconcile(maker, link_id, None)
    await reconcile(maker, link_id, None)
    rows = await _diff_rows(maker)  # nobody holds AAPL: every portfolio is told,
    assert sorted(str(r.portfolio_id) for r in rows) == sorted(map(str, pids * 2))
    assert [r.telegram for r in rows].count("pending") == 1  # Telegram once per link
    assert rows[0].telegram == "pending"


async def _hold(maker, qs, pid, link_id, qty="10", *, age=timedelta(hours=1)) -> None:
    """A broker fill of `qty` AAPL on `pid`, recorded `age` ago."""
    async with maker() as s:
        o = Order(portfolio_id=pid, symbol="AAPL", side=OrderSide.buy, type=OrderType.market,
                  qty=D(qty), status=OrderStatus.new, broker_link_id=link_id)
        s.add(o)
        await s.flush()
        quote = (await qs.get_quotes(["AAPL"]))["AAPL"]
        await execute_fill(s, qs, o.id, quote=quote, source="broker", fill_qty=D(qty),
                           fill_price=D(200), final=True)
        await s.execute(update(Fill).where(Fill.order_id == o.id)
                        .values(created_at=datetime.now(UTC) - age))
        discard_post_commit(s)
        await s.commit()


async def test_reconcile_skips_a_symbol_with_an_exit_in_flight(maker, qs):
    """The broker already sold, our fill is not recorded yet (the order is still open
    here): not a difference, the next reconciliation sees it settled."""
    (pid,), link_id = await _linked(maker, agent=False)
    await _hold(maker, qs, pid, link_id)
    async with maker() as s:
        s.add(Order(portfolio_id=pid, symbol="AAPL", side=OrderSide.sell,
                    type=OrderType.market, qty=D(10), status=OrderStatus.pending,
                    broker_link_id=link_id, broker_order_id="b-exit",
                    broker_sent_at=datetime.now(UTC)))
        await s.commit()
    _ReconcileAdapter.positions = {}
    assert [r.ok for r in await reconcile(maker, link_id, None)] == [True]
    assert await _owner_texts(maker) == []


async def test_reconcile_skips_a_symbol_filled_moments_ago(maker, qs):
    (pid,), link_id = await _linked(maker, agent=False)
    await _hold(maker, qs, pid, link_id, age=timedelta(seconds=5))
    _ReconcileAdapter.positions = {}  # the broker's positions read before the fill
    assert [r.ok for r in await reconcile(maker, link_id, None)] == [True]
    assert await _owner_texts(maker) == []


async def test_reconcile_reports_a_real_difference_once_orders_are_final(maker, qs):
    pids, link_id = await _linked(maker, 2, agent=False)
    await _hold(maker, qs, pids[1], link_id)
    _ReconcileAdapter.positions = {"AAPL": D(4)}
    rows = await reconcile(maker, link_id, None)
    assert {r.portfolio_id: r.ok for r in rows} == {pids[0]: True, pids[1]: False}
    texts = await _owner_texts(maker)
    assert len(texts) == 1
    assert "1 differenza (AAPL: nostra 10, broker 4)" in texts[0]


async def test_reconcile_broker_dust_below_the_increment_is_zero(maker):
    _, link_id = await _linked(maker, agent=False)
    _ReconcileAdapter.positions = {"BTC-USD": D("0.000000008")}
    assert [r.ok for r in await reconcile(maker, link_id, None)] == [True]
    _ReconcileAdapter.positions = {"BTC-USD": D("0.00000002")}  # not dust
    assert [r.ok for r in await reconcile(maker, link_id, None)] == [False]


async def test_reconcile_of_a_shared_link_names_the_link_and_the_holder(maker, qs):
    """Two owner's portfolios on one link, the position only in «Prova B»: one message,
    naming the link and Prova B, never telling Prova A it holds the symbol."""
    async with maker() as s:
        a = await create_portfolio(s, name="Prova A", initial_cash=D(0))
        b = await create_portfolio(s, name="Prova B", initial_cash=D(0))
        link = await create_link(s, "Alpaca Intraday", "fake_activity_test", {})
        await link_portfolio(s, a.id, link.id)
        await link_portfolio(s, b.id, link.id)
        await s.commit()
    await _hold(maker, qs, b.id, link.id)
    _ReconcileAdapter.positions = {"AAPL": D(4)}
    await reconcile(maker, link.id, None)
    await reconcile(maker, link.id, None)  # the same difference: told once
    texts = await _owner_texts(maker)
    assert len(texts) == 1
    assert "Alpaca Intraday" in texts[0] and "Prova B" in texts[0]
    assert "Prova A" not in texts[0]


async def test_reconcile_activity_goes_to_the_holder_only(maker, qs):
    pids, link_id = await _linked(maker, 2)
    await _hold(maker, qs, pids[0], link_id)
    _ReconcileAdapter.positions = {"AAPL": D(4)}
    await reconcile(maker, link_id, None)
    assert [(r.portfolio_id, r.telegram) for r in await _diff_rows(maker)] == [
        (pids[0], "pending")]


async def test_activity_keys_cleared_on_commit_and_rollback(maker):
    async with maker() as s:
        pid = (await _portfolio(s)).id
        await notify(s, portfolio_id=pid, kind="order.rejected",
                     payload={"order_id": uuid.uuid4(), "symbol": "AAPL"})
        assert ACTIVITY_KEYS in s.info
        await s.commit()
        assert ACTIVITY_KEYS not in s.info
        await notify(s, portfolio_id=pid, kind="order.rejected",
                     payload={"order_id": uuid.uuid4(), "symbol": "AAPL"})
        await s.rollback()
        assert ACTIVITY_KEYS not in s.info


async def test_unknown_agent_id_never_aborts(maker, qs):
    ghost = uuid.uuid4()  # UUID-shaped, no such agent
    async with maker() as s:
        p = await _portfolio(s, cash=100000)
        order = await place_order(s, qs, PlaceOrderRequest(
            portfolio_id=p.id, symbol="AAPL", side=OrderSide.buy, type=OrderType.market,
            qty=D(1), agent_id=str(ghost),
        ), now=OPEN)
        assert order.status == OrderStatus.filled
        await notify(s, portfolio_id=None, kind="price_alert", agent_id=str(ghost),
                     payload={"symbol": "AAPL"})
        await s.commit()
    async with maker() as s:
        rows = await _rows(s, agent_id=ghost)
    assert {r.type for r in rows} == {"order.filled", "order.accepted", "price_alert"}


async def test_record_activity_normalises_everything(db_session):
    p = await _portfolio(db_session)
    record_activity(db_session, ActivityDraft(
        "t" * 100, "warning", True, "s" * 900,
        {"amount": D("1.50"), "at": datetime(2026, 1, 1, tzinfo=UTC), "ids": {1},
         "order_id": uuid.uuid4()},
    ), portfolio_id=str(p.id), agent_id=12345)
    record_activity(db_session, ActivityDraft(
        "x", ActivityLevel.info, False, None, "not a dict",  # type: ignore[arg-type]
    ), portfolio_id=p.id, agent_id=None)
    rows = await _rows(db_session, portfolio_id=p.id)
    a, b = rows
    assert (len(a.type), a.level, len(a.summary), a.agent_id) == (64, "warning", 500, None)
    assert a.data["amount"] == "1.50" and a.data["ids"] == [1]
    assert (b.summary, b.data, b.telegram) == ("", {"value": "not a dict"}, None)


class _Opaque:
    def __str__(self) -> str:
        return "opa\x00que"


async def test_record_activity_strips_nul_and_stringifies_objects(db_session):
    p = await _portfolio(db_session)
    oid = uuid.uuid4()
    await notify(db_session, portfolio_id=p.id, kind="order.rejected", payload={
        "order_id": oid, "symbol": "AAPL", "message": "broker\x00 says no", "broker": True,
    })
    record_activity(db_session, ActivityDraft(
        "custom\x00type", ActivityLevel.info, False, "sum\x00mary",
        {"obj": _Opaque(), "nested": [{"k\x00": "v\x00"}], "n": 1, "ok": True},
    ), portfolio_id=p.id, agent_id=None)
    await db_session.flush()
    rejected = (await _rows(db_session, portfolio_id=p.id, type="order.rejected"))[0]
    assert rejected.summary == "Ordine rifiutato: AAPL: broker says no"
    assert rejected.data["message"] == "broker says no"
    custom = (await _rows(db_session, portfolio_id=p.id, type="customtype"))[0]
    assert custom.summary == "summary"
    assert custom.data == {"obj": "opaque", "nested": [{"k": "v"}], "n": 1, "ok": True}


# -- decisions -----------------------------------------------------------------------


async def _agent(session, name="dec"):
    agent, _ = await create_agent(session, f"{name}-{uuid.uuid4().hex[:6]}")
    return agent


async def test_log_decision_requires_read(db_session):
    p = await _portfolio(db_session)
    agent = await _agent(db_session)
    with pytest.raises(SMTError) as e:
        await log_decision(db_session, agent.id, kind="proposal", summary="x",
                           portfolio_id=p.id)
    assert e.value.code == ErrorCode.FORBIDDEN
    await assign_portfolio(db_session, agent.id, p.id, "read")
    d = await log_decision(db_session, agent.id, kind="proposal", summary="Compra AAPL",
                           portfolio_id=p.id)
    assert d.portfolio_id == p.id


@pytest.mark.parametrize(("kw", "field"), [
    ({"kind": "foo"}, "kind"),
    ({"summary": "   "}, "summary"),
    ({"summary": "x" * 501}, "summary"),
    ({"symbols": [f"S{i}" for i in range(51)]}, "symbols"),
    ({"symbols": ["X" * 33]}, "symbols"),
    ({"symbols": "AAPL"}, "symbols"),
    ({"details": {"blob": "x" * 9000}}, "details"),
    ({"details": ["not", "a", "dict"]}, "details"),
])
async def test_log_decision_validation(db_session, kw, field):
    agent = await _agent(db_session)
    args = {"kind": "proposal", "summary": "ok"} | kw
    with pytest.raises(SMTError) as e:
        await log_decision(db_session, agent.id, **args)
    assert e.value.code == ErrorCode.INVALID_ORDER
    assert e.value.details["field"] == field


async def test_log_decision_writes_activity(db_session):
    agent = await _agent(db_session)
    d = await log_decision(
        db_session, agent.id, kind="allocation", summary="  Più peso su BTC  ",
        symbols=["btc-usd", "BTC-USD", " eth-usd "], details={"pct": D("12.5")},
    )
    assert d.summary == "Più peso su BTC"
    assert d.symbols == ["BTC-USD", "ETH-USD"]
    assert d.details == {"pct": "12.5"}
    rows = await _rows(db_session, agent_id=agent.id)
    assert len(rows) == 1
    a = rows[0]
    assert (a.type, a.level, a.telegram, a.portfolio_id) == (
        "decision.allocation", "info", None, None)
    assert a.data == {"decision_id": d.id, "symbols": ["BTC-USD", "ETH-USD"],
                      "details": {"pct": "12.5"}}


async def test_log_decision_structured_fields_roundtrip(db_session):
    agent = await _agent(db_session)
    d = await log_decision(
        db_session, agent.id, kind="approval", summary="Ok all'acquisto",
        outcome="approvata", reason="  rischio entro i limiti  ", subject=" Acquisto AAPL ",
    )
    assert (d.outcome, d.reason, d.subject) == (
        "approvata", "rischio entro i limiti", "Acquisto AAPL")
    fresh = (await list_decisions(db_session, viewer_agent_id=None, agent_id=agent.id))[0]
    assert (fresh.outcome, fresh.reason, fresh.subject) == (
        "approvata", "rischio entro i limiti", "Acquisto AAPL")
    a = (await _rows(db_session, agent_id=agent.id))[0]
    assert a.data == {"decision_id": d.id, "symbols": [], "details": {},
                      "outcome": "approvata", "reason": "rischio entro i limiti",
                      "subject": "Acquisto AAPL"}


async def test_log_decision_without_new_fields_unchanged(db_session):
    agent = await _agent(db_session)
    d = await log_decision(db_session, agent.id, kind="veto", summary="No leva",
                           reason="   ", subject="")
    assert (d.outcome, d.reason, d.subject) == (None, None, None)
    a = (await _rows(db_session, agent_id=agent.id))[0]
    assert a.data == {"decision_id": d.id, "symbols": [], "details": {}}


@pytest.mark.parametrize(("kw", "field", "message"), [
    ({"outcome": "ok"}, "outcome",
     "outcome must be one of approvata, respinta, sospesa, modificata, informativa"),
    ({"reason": "x" * 301}, "reason", "reason must be at most 300 characters"),
    ({"subject": "x" * 201}, "subject", "subject must be at most 200 characters"),
])
async def test_log_decision_field_validation(db_session, kw, field, message):
    agent = await _agent(db_session)
    with pytest.raises(SMTError) as e:
        await log_decision(db_session, agent.id, kind="proposal", summary="ok", **kw)
    assert e.value.code == ErrorCode.INVALID_ORDER
    assert e.value.details["field"] == field
    assert e.value.message == message
    ok = await log_decision(db_session, agent.id, kind="proposal", summary="ok",
                            reason="x" * 300, subject="y" * 200, outcome=" sospesa ")
    assert (len(ok.reason), len(ok.subject), ok.outcome) == (300, 200, "sospesa")


async def test_list_decisions_filters_and_visibility(db_session):
    mine, hidden = await _portfolio(db_session), await _portfolio(db_session)
    me, other = await _agent(db_session, "me"), await _agent(db_session, "other")
    await assign_portfolio(db_session, me.id, mine.id, "read")
    await assign_portfolio(db_session, other.id, hidden.id, "trade")
    d1 = await log_decision(db_session, me.id, kind="proposal", summary="a",
                            portfolio_id=mine.id)
    d2 = await log_decision(db_session, other.id, kind="veto", summary="b")  # global
    d3 = await log_decision(db_session, other.id, kind="veto", summary="c",
                            portfolio_id=hidden.id)
    seen = {d.id for d in await list_decisions(db_session, viewer_agent_id=me.id, limit=500)}
    assert {d1.id, d2.id} <= seen and d3.id not in seen
    admin = await list_decisions(db_session, viewer_agent_id=None, agent_id=other.id)
    assert [d.id for d in admin] == [d3.id, d2.id]
    assert [d.id for d in await list_decisions(
        db_session, viewer_agent_id=None, agent_id=other.id, before_id=d3.id)] == [d2.id]
    assert [d.id for d in await list_decisions(
        db_session, viewer_agent_id=None, portfolio_id=mine.id, kind="proposal")] == [d1.id]
    assert await list_decisions(db_session, viewer_agent_id=None, agent_id=me.id,
                                kind="veto") == []
    assert (await db_session.get(Decision, d1.id)).kind == "proposal"


# -- feed --------------------------------------------------------------------------


async def _feed_setup(session):
    p = await _portfolio(session)
    agent = await _agent(session, "feed")
    await assign_portfolio(session, agent.id, p.id, "read")
    return p, agent


def _deposit(session, p, amount):
    queue_event(session, "portfolio.cash", {
        "portfolio_id": p.id, "type": "deposit", "amount": D(amount), "currency": "EUR",
    })


async def test_feed_cursor_contract(db_session):
    p, agent = await _feed_setup(db_session)
    for amount in (1, 2, 3):
        _deposit(db_session, p, amount)
    await _settle(db_session)
    mine = [r.id for r in await _rows(db_session, portfolio_id=p.id)]

    items, cursor = await list_feed(db_session, agent.id, after_id=None, since=None, limit=2)
    assert [i["id"] for i in items] == mine[::-1][:2]  # newest first
    assert cursor == mine[-1]
    assert items[0]["summary"] == "Deposito di 3 EUR"
    assert items[0]["portfolio"] == p.name and items[0]["portfolio_id"] == p.id

    items, cursor = await list_feed(db_session, agent.id, after_id=mine[0], since=None,
                                    limit=10)
    assert [i["id"] for i in items] == mine[1:]  # ascending
    assert cursor == mine[-1]
    items, again = await list_feed(db_session, agent.id, after_id=cursor, since=None, limit=10)
    assert items == [] and again == cursor  # unchanged when nothing is new

    with pytest.raises(SMTError) as e:
        await list_feed(db_session, agent.id, after_id=mine[-1] + 10_000, since=None, limit=10)
    assert e.value.code == ErrorCode.INVALID_ORDER and e.value.details["field"] == "after_id"
    assert e.value.message == "unknown after_id"


@pytest.mark.parametrize("how", ["archived", "unassigned", "never_visible"])
async def test_feed_cursor_stays_valid_when_its_row_is_hidden(db_session, how):
    p, agent = await _feed_setup(db_session)
    other = await _portfolio(db_session)
    await assign_portfolio(db_session, agent.id, other.id, "read")
    hidden = await _portfolio(db_session)
    cursor_portfolio = hidden if how == "never_visible" else p
    _deposit(db_session, cursor_portfolio, 1)
    await _settle(db_session)
    cursor = (await _rows(db_session, portfolio_id=cursor_portfolio.id))[-1].id
    if how == "archived":
        p.status = PortfolioStatus.archived
    elif how == "unassigned":
        await unassign_portfolio(db_session, agent.id, p.id)
    _deposit(db_session, other, 2)
    await _settle(db_session)
    newer = (await _rows(db_session, portfolio_id=other.id))[-1].id
    items, nxt = await list_feed(db_session, agent.id, after_id=cursor, since=None, limit=10)
    assert [i["id"] for i in items] == [newer] and nxt == newer
    items, nxt = await list_feed(db_session, agent.id, after_id=nxt, since=None, limit=10)
    assert items == [] and nxt == newer


async def test_feed_first_cursor_is_settled(db_session):
    p, agent = await _feed_setup(db_session)
    _deposit(db_session, p, 1)
    await _settle(db_session)
    settled = (await _rows(db_session, portfolio_id=p.id))[-1].id
    _deposit(db_session, p, 2)
    fresh = (await _rows(db_session, portfolio_id=p.id))[-1]
    await db_session.execute(
        update(Activity).where(Activity.id == fresh.id).values(ts=datetime.now(UTC))
    )
    items, cursor = await list_feed(db_session, agent.id, after_id=None, since=None, limit=10)
    assert [i["id"] for i in items][:2] == [fresh.id, settled]  # fresh rows still shown
    assert cursor == settled  # but the cursor stays behind them
    items, cursor = await list_feed(db_session, agent.id, after_id=cursor, since=None, limit=10)
    assert items == [] and cursor == settled
    await _settle(db_session)
    items, cursor = await list_feed(db_session, agent.id, after_id=cursor, since=None, limit=10)
    assert [i["id"] for i in items] == [fresh.id] and cursor == fresh.id


async def test_feed_settle_window(db_session):
    p, agent = await _feed_setup(db_session)
    _deposit(db_session, p, 1)
    await _settle(db_session)
    cursor = (await _rows(db_session, portfolio_id=p.id))[-1].id
    _deposit(db_session, p, 2)
    fresh = (await _rows(db_session, portfolio_id=p.id))[-1]
    await db_session.execute(
        update(Activity).where(Activity.id == fresh.id).values(ts=datetime.now(UTC))
    )
    items, nxt = await list_feed(db_session, agent.id, after_id=cursor, since=None, limit=10)
    assert items == [] and nxt == cursor
    await _settle(db_session)
    items, nxt = await list_feed(db_session, agent.id, after_id=cursor, since=None, limit=10)
    assert [i["id"] for i in items] == [fresh.id] and nxt == fresh.id


async def test_feed_since(db_session):
    p, agent = await _feed_setup(db_session)
    _deposit(db_session, p, 1)
    await _settle(db_session)
    row = (await _rows(db_session, portfolio_id=p.id))[-1]
    items, _ = await list_feed(db_session, agent.id, after_id=None, since=row.ts, limit=500)
    assert row.id not in [i["id"] for i in items]
    items, nxt = await list_feed(db_session, agent.id, after_id=None,
                                 since=row.ts - timedelta(microseconds=1), limit=500)
    assert [i["id"] for i in items] == [row.id] and nxt == row.id  # ascending, cursor


async def test_feed_visibility(db_session, seeded):
    p, agent = await _feed_setup(db_session)
    hidden = await _portfolio(db_session)
    other = await _agent(db_session, "other")
    _deposit(db_session, p, 1)
    _deposit(db_session, hidden, 1)
    await notify(db_session, portfolio_id=None, kind="price_alert", agent_id=str(other.id),
                 payload={"symbol": "AAPL"})
    await notify(db_session, portfolio_id=None, kind="price_alert", agent_id=str(agent.id),
                 payload={"symbol": "MSFT"})
    other_global = await log_decision(db_session, other.id, kind="veto", summary="global")
    await set_kill_switch_and_cancel(db_session, True, cancel_open=False)
    await _settle(db_session)

    rows = await _rows(db_session)
    by = {(r.type, r.portfolio_id, r.agent_id): r.id for r in rows}
    items, _ = await list_feed(db_session, agent.id, after_id=None, since=None, limit=500)
    seen = {i["id"] for i in items}
    assert by[("portfolio.cash", p.id, None)] in seen
    assert by[("portfolio.cash", hidden.id, None)] not in seen
    assert by[("price_alert", None, other.id)] not in seen
    assert by[("price_alert", None, agent.id)] in seen
    assert by[("decision.veto", None, other.id)] in seen
    assert by[("kill_switch", None, None)] in seen
    decision = next(i for i in items if i["type"] == "decision.veto")
    assert decision["agent"] == other.name and decision["agent_id"] == other.id
    assert decision["data"]["decision_id"] == other_global.id


async def test_feed_already_sent_flag(db_session):
    p, agent = await _feed_setup(db_session)
    states = ("pending", "queued", "digest", "skipped", "failed", None)
    for amount in range(1, len(states) + 1):
        _deposit(db_session, p, amount)
    await _settle(db_session)
    rows = await _rows(db_session, portfolio_id=p.id)
    for row, state in zip(rows, states, strict=True):
        row.telegram = state
    await db_session.flush()
    items, _ = await list_feed(db_session, agent.id, after_id=None, since=None, limit=10)
    flags = {i["id"]: i["already_sent"] for i in items}
    # direct events are SMTrading's job (sent, queued or still to plan): never repeat them
    assert [flags[r.id] for r in rows] == [True, True, True, False, False, False]


async def test_global_live_alerts_are_never_visible_to_agents(db_session):
    """A live.* alert with no portfolio (e.g. arming a link that has none yet) is for the
    admins and Telegram only: no agent may read it in the feed (it names the link)."""
    from smtrading.brokers.live.protect import live_alert

    agent, _ = await create_agent(db_session, f"ag-{uuid.uuid4().hex[:6]}")
    await live_alert(db_session, kind="armed", summary="Denaro reale attivato su Conto X",
                     portfolio_id=None, link_id=None, data={"link_name": "Conto X"})
    record_activity(db_session, ActivityDraft("system.note", ActivityLevel.info, False,
                                              "nota globale", {}),
                    portfolio_id=None, agent_id=None)
    await _settle(db_session)
    items, _ = await list_feed(db_session, agent.id, limit=50)
    types = [i["type"] for i in items]
    assert not any(t.startswith("live.") for t in types)
    assert "system.note" in types  # other global rows stay visible


async def test_feed_compacts_large_decision_details(db_session):
    """Agents read the feed in one tool call: a decision's long details (backtest stats,
    reports) are compacted in the feed — the full text stays in get_decisions."""
    from smtrading.activity.service import FEED_TEXT_MAX

    agent, _ = await create_agent(db_session, f"ag-{uuid.uuid4().hex[:6]}")
    big = {"ref": "STR-9", "status": "approvata", "reason": "x" * 2000,
           "dev": {"sharpe": "1", "trades": 10, "notes": "y" * 3000}, "symbols": ["AAA"]}
    record_activity(db_session, ActivityDraft("decision.other", ActivityLevel.info, False,
                                              "decisione", {"decision_id": 1, "details": big,
                                                            "symbols": ["AAA"]}),
                    portfolio_id=None, agent_id=None)
    await _settle(db_session)
    items, _ = await list_feed(db_session, agent.id, limit=50)
    [item] = [i for i in items if i["type"] == "decision.other"]
    details = item["data"]["details"]
    assert details["ref"] == "STR-9" and details["status"] == "approvata"
    assert len(details["reason"]) <= FEED_TEXT_MAX + 1
    assert "dev" not in details
    assert item["data"]["details_compact"] is True
    assert item["data"]["decision_id"] == 1
