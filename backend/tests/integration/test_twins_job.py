"""«Gemelli senza agenti», the worker job and the route on a committed database: a restart
mid-day places nothing twice (Review Focus 1), a market holiday or half day evaluates no
closed day and the orders wait for the next session (Review Focus 3), the CLI's
`twins-setup` prints what it created, the campaign's comparison route reads for every
user."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import argparse
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from test_admin_users import env  # noqa: F401
from test_twins import FALLING, RSI, SYM, _bars

from smtrading.activity.models import Decision
from smtrading.agents import service as agents
from smtrading.campaigns.models import Campaign, CampaignPortfolio
from smtrading.cli import run_command
from smtrading.engine.models import Order, OrderStatus
from smtrading.engine.quotesource import FakeMarketData
from smtrading.events import discard_post_commit
from smtrading.instruments.market_hours import set_closures
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import EquitySnapshot, JobRun, SnapshotKind
from smtrading.seed import run_seed
from smtrading.twins.core import JOB, run_key
from smtrading.twins.job import TwinsJob

D = Decimal
WED = date(2026, 11, 25)
FRI = date(2026, 11, 27)


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


def _qs() -> FakeMarketData:
    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote(SYM, D("174.9"), D("175.1"), D(175))
    qs.set_bars(SYM, _bars(FALLING, WED))
    return qs


async def _setup(sm, qs) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, str]:
    """(original, twin, campaign, the CLI output of twins-setup)."""
    async with sm() as s:
        await run_seed(s)
        ceo, _ = await agents.create_agent(s, f"CEO {uuid.uuid4().hex[:6]}")
        original = await create_portfolio(s, name="Portafoglio Prova", initial_cash=D(10000))
        c = Campaign(name="Campagna gemelli", start_date=date(2026, 11, 23),
                     end_date=date(2026, 12, 22), status="attiva")
        s.add(c)
        await s.flush()
        s.add(CampaignPortfolio(campaign_id=c.id, portfolio_id=original.id))
        s.add(EquitySnapshot(portfolio_id=original.id,
                             ts=datetime(2026, 11, 22, 12, tzinfo=UTC),
                             kind=SnapshotKind.periodic, equity_eur=D(10000),
                             cash_eur=D(10000), exposure_eur=D(0), margin_used_eur=D(0)))
        s.add(Decision(agent_id=ceo.id, kind="strategy", summary="RSI rapido",
                       details={"ref": "STR-J1", "status": "approvata",
                                "strategy": "rsi_reversion", "timeframe": "1d",
                                "params": RSI}, symbols=[SYM], portfolio_id=original.id))
        discard_post_commit(s)
        await s.commit()
        original_id, campaign_id = original.id, c.id
    code, out = await run_command(argparse.Namespace(command="twins-setup"), sm, qs, None)
    assert code == 0, out
    async with sm() as s:
        twin_id = await s.scalar(select(Portfolio.id).where(
            Portfolio.twin_of_id == original_id))
    return original_id, twin_id, campaign_id, out


async def _orders(sm, twin_id) -> list[Order]:
    async with sm() as s:
        return list(await s.scalars(select(Order).where(Order.portfolio_id == twin_id)
                                    .order_by(Order.created_at)))


async def _runs(sm) -> set[str]:
    async with sm() as s:
        return set(await s.scalars(select(JobRun.key).where(JobRun.job == JOB)))


async def test_restart_mid_day_and_holiday_place_nothing_twice(env):
    qs = _qs()
    _, twin_id, _, out = await _setup(env.sm, qs)
    assert out.startswith("creato: «Gemello · Portafoglio Prova» da «Portafoglio Prova»")
    assert "capitale 10000.00 EUR" in out and out.endswith(
        "Gemelli creati: 1, già presenti: 0.")
    _, again = await run_command(argparse.Namespace(command="twins-setup"), env.sm, qs, None)
    assert again.startswith("già presente: «Gemello · Portafoglio Prova»")

    # before the close + 30 minutes: nothing is due
    early = TwinsJob(env.sm, qs, clock=lambda: datetime(2026, 11, 25, 21, 20, tzinfo=UTC))
    assert await early.tick() == {"twins": 1, "evaluated": 0}
    assert await _orders(env.sm, twin_id) == []

    after = lambda: datetime(2026, 11, 25, 21, 40, tzinfo=UTC)
    assert (await TwinsJob(env.sm, qs, clock=after).tick())["evaluated"] == 1
    [entry] = await _orders(env.sm, twin_id)
    assert entry.status == OrderStatus.queued
    # the worker restarts mid-evening: a new job, the same day, nothing new
    assert (await TwinsJob(env.sm, qs, clock=after).tick())["evaluated"] == 0
    assert len(await _orders(env.sm, twin_id)) == 1
    assert await _runs(env.sm) == {run_key(twin_id, "NASDAQ", WED)}

    # Thanksgiving: no session, no evaluation of the day; Wednesday's order still waits
    holiday = TwinsJob(env.sm, qs, clock=lambda: datetime(2026, 11, 26, 22, tzinfo=UTC))
    assert (await holiday.tick())["evaluated"] == 0
    assert await _runs(env.sm) == {run_key(twin_id, "NASDAQ", WED)}
    assert [o.status for o in await _orders(env.sm, twin_id)] == [OrderStatus.queued]

    # Friday's half day: due at 18:30 UTC; its bar is not there yet: it waits (no claim)
    friday = TwinsJob(env.sm, qs, clock=lambda: datetime(2026, 11, 27, 18, 40, tzinfo=UTC))
    assert (await friday.tick())["evaluated"] == 0
    assert run_key(twin_id, "NASDAQ", FRI) not in await _runs(env.sm)
    qs.set_bars(SYM, _bars(FALLING, FRI))
    assert (await friday.tick())["evaluated"] == 1
    assert run_key(twin_id, "NASDAQ", FRI) in await _runs(env.sm)
    assert len(await _orders(env.sm, twin_id)) == 1  # its entry still waits for the open


async def test_campaign_twins_route_reads_the_comparison(env):
    qs = _qs()
    original_id, twin_id, campaign_id, _ = await _setup(env.sm, qs)
    email, _ = await env.add_user("viewer")
    c = await env.client(email)
    r = await c.get(f"/api/campaigns/{campaign_id}/twins")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["start_date"] == "2026-11-23"
    [row] = body["rows"]
    assert row["id"] == str(original_id) and row["start_eur"] == "10000"
    assert row["twin"]["id"] == str(twin_id)
    assert row["twin"]["name"] == "Gemello · Portafoglio Prova"
    assert [s["ref"] for s in row["twin"]["strategies"]] == ["STR-J1"] and row["note"] is None
    assert (await c.get(f"/api/campaigns/{uuid.uuid4()}/twins")).status_code == 404
    async with env.sm() as s:  # never a campaign portfolio itself
        assert await s.scalar(select(func.count()).select_from(CampaignPortfolio).where(
            CampaignPortfolio.portfolio_id == twin_id)) == 0


async def test_routes_refuse_to_link_count_or_assign_a_twin(env):
    """A twin never enters the totals, never gets an agent nor a broker account, in plain
    Italian; the portfolio list flags it."""
    from smtrading.brokers.models import BrokerLink
    from smtrading.common.config import get_settings
    from smtrading.common.crypto import encrypt_json

    _, twin_id, _, _ = await _setup(env.sm, _qs())
    async with env.sm() as s:
        agent, _ = await agents.create_agent(s, f"PM {uuid.uuid4().hex[:6]}")
        link = BrokerLink(name=f"prova {uuid.uuid4().hex[:6]}", kind="alpaca_paper",
                          config_encrypted=encrypt_json({}, get_settings().master_key))
        s.add(link)
        await s.commit()
        agent_id, link_id = agent.id, link.id
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    r = await c.patch(f"/api/portfolios/{twin_id}", json={"in_totals": True})
    assert r.status_code == 403 and "resta fuori dai totali" in r.json()["message"], r.text
    r = await c.patch(f"/api/portfolios/{twin_id}", json={"neurograph_export": False})
    assert r.status_code == 403 and "vanno sempre al Sestante" in r.json()["message"], r.text
    r = await c.put(f"/api/agents/{agent_id}/portfolios",
                    json=[{"portfolio_id": str(twin_id), "permission": "read"}])
    assert r.status_code == 403 and "nessun agente può accedervi" in r.json()["message"]
    r = await c.put(f"/api/portfolios/{twin_id}/broker-link",
                    json={"broker_link_id": str(link_id)})
    assert r.status_code == 403 and "broker simulato" in r.json()["message"]
    async with env.sm() as s:
        twin = await s.get(Portfolio, twin_id)
        assert twin.in_totals is False and twin.broker_link_id is None
        assert twin.neurograph_export is True
    listed = {p["id"]: p for p in (await c.get("/api/portfolios?all=1")).json()}
    assert listed[str(twin_id)]["twin_of_id"] is not None
