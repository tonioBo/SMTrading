"""The Laboratorio's trials (owner 12/12): one hidden 4.000 EUR portfolio per sperimentale lab strategy, opened and
ended from the lifecycle, run by SMTrading on the nightly signals with the backtester's rules."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from smtrading.activity.models import Decision
from smtrading.agents.models import Agent
from smtrading.lab import prove
from smtrading.lab.criteria import Criteria
from smtrading.lab.lifecycle import lab_lifecycle
from smtrading.lab.models import LabProva
from smtrading.portfolios.models import Portfolio, hidden_portfolio_ids
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed

D = Decimal
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


async def _ceo(s):
    await run_seed(s)
    ceo = Agent(name="CEO", token_prefix=uuid.uuid4().hex[:8], token_hash="x")
    s.add(ceo)
    await s.flush()
    return ceo


async def _status(s, ceo, ref, status, at=None):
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
