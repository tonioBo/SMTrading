"""The Laboratorio's hard rules in the order path and in the broker link."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from smtrading.activity.models import Decision
from smtrading.agents.models import Agent
from smtrading.brokers.service import link_portfolio
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.seed import run_seed

D = Decimal
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("199.90"), D("200.00"), D("199.95"))
    return q


@pytest.fixture
async def world(db_session):
    await run_seed(db_session)
    agent = Agent(name="CEO", token_prefix=uuid.uuid4().hex[:8],
                  token_hash="x")
    db_session.add(agent)
    lab = await create_portfolio(db_session, name=f"LAB-{uuid.uuid4().hex[:6]}",
                                 initial_cash=D(20000), leverage=D(1))
    lab.lab = True
    other = await create_portfolio(db_session, name=f"P-{uuid.uuid4().hex[:6]}",
                                   initial_cash=D(20000), leverage=D(1))
    await db_session.flush()
    return agent, lab, other


async def _status(s, agent, ref, status):
    s.add(Decision(agent_id=agent.id, kind="strategy", summary=f"{ref} {status}",
                   details={"ref": ref, "status": status}))
    await s.flush()


async def _proposal(s, agent, pf, prop, ref):
    s.add(Decision(agent_id=agent.id, portfolio_id=pf.id, kind="proposal", summary="proposta",
                   details={"ref": prop, "strategy_id": ref}))
    await s.flush()


async def _buy(s, qs, agent, pf, coid, side=OrderSide.buy, **kw):
    return await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=pf.id, symbol="AAPL", side=side, type=OrderType.market, qty=D(1),
        client_order_id=coid, agent_id=str(agent.id), **kw), now=OPEN)


async def test_lab_entry_without_lab_ref_forbidden(db_session, qs, world):
    agent, lab, _ = world
    await _proposal(db_session, agent, lab, "PROP-LAB-20261110-1500-1", "STR-7")
    with pytest.raises(SMTError) as e:
        await _buy(db_session, qs, agent, lab, "PROP-LAB-20261110-1500-1")
    assert e.value.code == ErrorCode.FORBIDDEN and "non prende più nuove entrate" in e.value.message


@pytest.mark.parametrize("status", ["sperimentale", "new", "new_reale"])
async def test_old_shared_lab_takes_no_new_entries(db_session, qs, world, status):
    """Owner 12/12: the strategies in trial are run by SMTrading in their own hidden portfolio; the old shared
    Laboratorio is kept for its history only."""
    agent, lab, _ = world
    await _status(db_session, agent, "LAB-1", status)
    await _proposal(db_session, agent, lab, "PROP-LAB-20261110-1500-2", "LAB-1")
    with pytest.raises(SMTError) as e:
        await _buy(db_session, qs, agent, lab, "PROP-LAB-20261110-1500-2")
    assert e.value.code == ErrorCode.FORBIDDEN and "vecchio Laboratorio condiviso" in e.value.message


async def test_trial_portfolio_refuses_agents_entries(db_session, qs, world):
    from smtrading.lab import prove
    from smtrading.lab.lifecycle import lab_lifecycle
    from smtrading.lab.models import LabProva, LabStrategy
    agent, _, _ = world
    db_session.add(LabStrategy(ref="LAB-1", code="# x", sha256="3" * 64, declaration={
        "universe": ["AAPL"], "description": "una strategia di prova del laboratorio"}))
    await _status(db_session, agent, "LAB-1", "sperimentale")
    await prove.apri_e_chiudi(db_session, datetime.now(UTC), await lab_lifecycle(db_session), {})
    t = await db_session.scalar(select(LabProva))
    trial = await db_session.get(Portfolio, t.portfolio_id)
    for prop, ref in (("PROP-T-20261110-1500-1", "STR-7"), ("PROP-T-20261110-1500-2", "LAB-1")):
        await _proposal(db_session, agent, trial, prop, ref)
        with pytest.raises(SMTError) as e:
            await _buy(db_session, qs, agent, trial, prop)
        assert e.value.code == ErrorCode.FORBIDDEN and "nessun agente vi apre posizioni" in e.value.message


async def test_experimental_entry_elsewhere_forbidden(db_session, qs, world):
    agent, _, other = world
    await _status(db_session, agent, "LAB-1", "sperimentale")
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-1", "LAB-1")
    with pytest.raises(SMTError) as e:
        await _buy(db_session, qs, agent, other, "PROP-P-20261110-1500-1")
    assert e.value.code == ErrorCode.FORBIDDEN and "la sperimentazione la conduce SMTrading" in e.value.message


async def test_new_allowed_elsewhere(db_session, qs, world):
    agent, _, other = world
    await _status(db_session, agent, "LAB-1", "new")
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-2", "LAB-1")
    assert (await _buy(db_session, qs, agent, other, "PROP-P-20261110-1500-2")).id


async def test_exits_always_allowed_on_lab(db_session, qs, world):
    agent, lab, _ = world
    await _status(db_session, agent, "LAB-1", "sperimentale")
    await _proposal(db_session, agent, lab, "PROP-LAB-20261110-1500-3", "LAB-1")
    await _buy(db_session, qs, agent, lab, "PROP-LAB-20261110-1500-3", source="system")  # an old position
    await _status(db_session, agent, "LAB-1", "ritirata")
    sell = await _buy(db_session, qs, agent, lab, "CLOSE-LAB-1", side=OrderSide.sell)
    assert sell.id is not None


async def test_lab_portfolio_never_links(db_session, world):
    _, lab, _ = world
    with pytest.raises(SMTError) as e:
        await link_portfolio(db_session, lab.id, uuid.uuid4())
    assert e.value.code == ErrorCode.FORBIDDEN and "non si collega mai" in e.value.message
    assert (await db_session.execute(select(Portfolio.broker_link_id).where(
        Portfolio.id == lab.id))).scalar_one() is None


async def test_criteria_without_trades(db_session, world):
    from datetime import date

    from smtrading.lab.criteria import lab_criteria
    from smtrading.lab.lifecycle import lab_lifecycle
    agent, _, _ = world
    await _status(db_session, agent, "LAB-9", "sperimentale")
    states = await lab_lifecycle(db_session)
    q = FakeQuoteSource()
    c = (await lab_criteria(db_session, q, {"LAB-9": states["LAB-9"]},
                            date.today() + __import__("datetime").timedelta(days=40)))["LAB-9"]
    assert c.closed_trades == 0 and c.trading_days >= 20 and not c.all_met


async def _real_linked(s, pf):
    from smtrading.brokers.models import BrokerLink
    link = BrokerLink(name=f"Reale {uuid.uuid4().hex[:6]}", kind="alpaca_live", live_state="armed")
    s.add(link)
    await s.flush()
    pf.broker_link_id = link.id
    await s.flush()
    return pf


@pytest.mark.parametrize("status", ["ritirata", "respinta"])
async def test_inactive_lab_ref_refused_on_a_paper_portfolio(db_session, qs, world, status):
    """I-1: a LAB ref that is not active does not fall through to the usual rules."""
    agent, _, other = world
    await _status(db_session, agent, "LAB-1", "new")
    await _status(db_session, agent, "LAB-1", status)
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-7", "LAB-1")
    with pytest.raises(SMTError) as e:
        await _buy(db_session, qs, agent, other, "PROP-P-20261110-1500-7")
    assert e.value.code == ErrorCode.FORBIDDEN and "non attiva" in e.value.message


async def test_unknown_lab_ref_refused_on_a_paper_portfolio(db_session, qs, world):
    agent, _, other = world
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-8", "LAB-77")
    with pytest.raises(SMTError) as e:
        await _buy(db_session, qs, agent, other, "PROP-P-20261110-1500-8")
    assert e.value.code == ErrorCode.FORBIDDEN and "non attiva" in e.value.message


async def test_retired_lab_ref_refused_on_a_real_linked_portfolio(db_session, world):
    from smtrading.lab.rules import check_lab_entry
    agent, _, other = world
    await _status(db_session, agent, "LAB-1", "new_reale")
    await _status(db_session, agent, "LAB-1", "ritirata")
    await _real_linked(db_session, other)
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-9", "LAB-1")
    with pytest.raises(SMTError) as e:
        await check_lab_entry(db_session, other, "PROP-P-20261110-1500-9")
    assert e.value.code == ErrorCode.FORBIDDEN and "non attiva" in e.value.message


async def test_new_reale_on_a_real_linked_portfolio_only_with_the_owner_yes(db_session, world):
    from smtrading.lab.rules import check_lab_entry
    agent, _, other = world
    await _status(db_session, agent, "LAB-1", "new_reale")
    await _real_linked(db_session, other)
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-10", "LAB-1")
    with pytest.raises(SMTError) as e:
        await check_lab_entry(db_session, other, "PROP-P-20261110-1500-10")
    assert e.value.code == ErrorCode.FORBIDDEN and "sì di Matteo" in e.value.message
    from smtrading.consensi import service as consensi
    await consensi.si(db_session, "LAB-1", "matteo@example.com", D(500), datetime.now(UTC))
    await check_lab_entry(db_session, other, "PROP-P-20261110-1500-10")


async def test_new_refused_on_a_real_linked_portfolio(db_session, world):
    from smtrading.lab.rules import check_lab_entry
    agent, _, other = world
    await _status(db_session, agent, "LAB-1", "new")
    await _real_linked(db_session, other)
    await _proposal(db_session, agent, other, "PROP-P-20261110-1500-11", "LAB-1")
    with pytest.raises(SMTError) as e:
        await check_lab_entry(db_session, other, "PROP-P-20261110-1500-11")
    assert e.value.code == ErrorCode.FORBIDDEN and "new_reale" in e.value.message


async def test_only_the_ceo_decides_lab_statuses(db_session, world):
    """I-2: a LAB status logged by another agent (the Sperimentatore) has no effect."""
    from smtrading.lab.lifecycle import lab_lifecycle
    ceo, _, _ = world
    exp = Agent(name="Sperimentatore", token_prefix=uuid.uuid4().hex[:8], token_hash="x")
    db_session.add(exp)
    await db_session.flush()
    await _status(db_session, exp, "LAB-5", "new_reale")
    assert "LAB-5" not in await lab_lifecycle(db_session)
    await _status(db_session, ceo, "LAB-5", "new_reale")
    assert (await lab_lifecycle(db_session))["LAB-5"].status == "new_reale"
    await _status(db_session, exp, "LAB-5", "ritirata")
    assert (await lab_lifecycle(db_session))["LAB-5"].status == "new_reale"
