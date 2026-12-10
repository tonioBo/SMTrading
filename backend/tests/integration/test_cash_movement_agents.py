"""Money moving on the real accounts, point 5 of the spec (Matteo, 10/12: «gli agenti se ne
accorgono da soli»): every movement one `cash.movement` warning in the agents' feed, with the
account's value in EUR before and after; a change of 10 % or more one Paperclip issue to the
CEO, once per movement.

The fake broker of test_cash_movements behind the live gate; Paperclip is a fake writer."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
import test_cash_movements as base
from sqlalchemy import select
from test_cash_movements import NOW, etoro_link, live_link, messages, seeded

from smtrading.activity.models import Activity
from smtrading.activity.service import list_feed
from smtrading.agents.models import Agent, AgentPortfolio
from smtrading.brokers.cash_movement_agents import (
    EVENT,
    find_ceo,
    issue_title,
    tell_portal_move,
    wake_ceo,
)
from smtrading.brokers.cash_movements import save_settings, watch_cash_movements
from smtrading.brokers.live.models import CashMovement
from smtrading.paperclip.client import PaperclipError
from smtrading.paperclip.config import save_config
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio, deposit
from smtrading.risk.models import RiskProfile

D = Decimal
# the fixtures of test_cash_movements (environment, database, quotes, fake broker)
_env, maker, qs, broker = base._env, base.maker, base.qs, base.broker


class FakeIssues:
    """Stands for PaperclipIssues: records the issues, fails on demand."""

    def __init__(self):
        self.created: list[dict] = []
        self.fail: str | None = None
        self.agents_list = [{"id": "pc-ceo", "name": "CEO SMTrading", "role": "ceo"},
                            {"id": "pc-rm", "name": "Risk Manager", "role": "general"}]
        self.lookups: list[str] = []
        self.existing: dict[str, str] = {}

    def __call__(self, cfg):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def agents(self):
        if self.fail:
            raise PaperclipError(self.fail)
        return self.agents_list

    async def open_issue_with_title(self, title):
        self.lookups.append(title)
        return self.existing.get(title)

    async def create_issue_record(self, *, title, description, assignee_agent_id,
                                  priority="critical"):
        if self.fail:
            raise PaperclipError(self.fail)
        self.created.append({"title": title, "description": description,
                             "assignee": assignee_agent_id, "priority": priority})
        n = len(self.created)
        return f"uuid-{n}", f"SMT-{n}"


async def paperclip(maker, enabled=True):
    async with maker() as s:
        await save_config(s, base_url="https://pc.example.test", company_id="c1",
                          board_key="pcp_board_KEY", enabled=enabled, agent_map={}, by="t")
        await s.commit()


async def agent_on(maker, pid) -> uuid.UUID:
    async with maker() as s:
        a = Agent(name=f"agent-{uuid.uuid4().hex[:6]}", token_prefix=uuid.uuid4().hex[:8],
                  token_hash="x")
        s.add(a)
        await s.flush()
        s.add(AgentPortfolio(agent_id=a.id, portfolio_id=pid, permission="trade"))
        await s.commit()
        return a.id


async def events(maker, type_=EVENT) -> list[Activity]:
    async with maker() as s:
        return list(await s.scalars(select(Activity).where(Activity.type == type_)
                                    .order_by(Activity.id)))


async def rows(maker) -> list[CashMovement]:
    async with maker() as s:
        return list(await s.scalars(select(CashMovement).order_by(CashMovement.id)))


async def run(broker, qs, issues=None):
    return await watch_cash_movements(broker.maker, qs, now=NOW,
                                      live_http_factory=broker.factory,
                                      issues_factory=issues or FakeIssues())


# --- the event --------------------------------------------------------------------------


async def test_booked_deposit_is_one_warning_with_values(maker, qs, broker):
    await paperclip(maker)
    _, [pid] = await live_link(maker, cash=D(100))  # 100 USD = 80 EUR
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    await run(broker, qs)
    [ev] = await events(maker)
    assert ev.level == "warning" and ev.portfolio_id == pid and ev.telegram is None
    d = ev.data
    assert (d["kind"], d["category"], d["amount"], d["currency"]) == (
        "CSD", "versamento", "500", "USD")
    assert D(d["amount_eur"]) == D(400)
    assert D(d["value_before_eur"]) == D(80) and D(d["value_after_eur"]) == D(480)
    assert D(d["change_pct"]) == D(500)
    assert d["booked"] is True and d["source"] == "broker"
    assert "80,00 €" in ev.summary and "480,00 €" in ev.summary
    # the plain «Deposito» activity is not recorded on top of it
    assert [e for e in await events(maker, "portfolio.cash")
            if e.portfolio_id == pid and D(e.data["amount"]) == D(500)] == []
    [row] = await rows(maker)
    assert row.activity_id == ev.id and row.ceo_status == "avvisato"


async def test_not_booked_movement_counts_the_broker_value(maker, qs, broker):
    await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    async with maker() as s:
        await save_settings(s, auto_book=False)
        await s.commit()
    broker.fake.alpaca_cash_activity("INT", D("1.25"), "2026-12-10")
    await run(broker, qs)
    [ev] = await events(maker)
    assert ev.data["booked"] is False
    assert D(ev.data["value_before_eur"]) == D(80) and D(ev.data["value_after_eur"]) == D(81)
    [row] = await rows(maker)
    assert row.ceo_status is None  # 1.25 % : the CEO is not woken


async def test_seeding_tells_nothing(maker, qs, broker):
    await live_link(maker, cash=D(100))
    broker.fake.alpaca_cash_activity("CSD", D(100), "2026-12-05")
    await run(broker, qs)
    assert await events(maker) == []


async def test_portal_deposit_then_match_is_one_event(maker, qs, broker):
    await paperclip(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    async with maker() as s:
        p = await s.get(Portfolio, pid)
        journal = await deposit(s, pid, D(300), "USD", author_id="admin@example.com",
                                activity=False)
        await tell_portal_move(s, qs, p, journal, D(300), "USD", author="admin@example.com")
        await s.commit()
    [ev] = await events(maker)
    assert ev.data["source"] == "portale" and ev.data["journal_id"] == str(journal.id)
    assert D(ev.data["value_before_eur"]) == D(80) and D(ev.data["value_after_eur"]) == D(320)
    broker.fake.alpaca_cash_activity("CSD", D(300), "2026-12-10")
    issues = FakeIssues()
    await run(broker, qs, issues)
    assert len(await events(maker)) == 1
    [row] = await rows(maker)
    assert row.status == "abbinato" and row.activity_id == ev.id
    assert row.value_before_eur == D(80) and row.ceo_status == "avvisato"
    assert len(issues.created) == 1


async def test_portal_registration_resolves_the_open_row(maker, qs, broker):
    """A movement told while still to register, then registered from the portal: the row
    is matched, no second event."""
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    async with maker() as s:
        await save_settings(s, auto_book=False)
        await s.commit()
    broker.fake.alpaca_cash_activity("CSD", D(50), "2026-12-10")
    await run(broker, qs)
    async with maker() as s:
        p = await s.get(Portfolio, pid)
        journal = await deposit(s, pid, D(50), "USD", author_id="a@example.com",
                                activity=False)
        await tell_portal_move(s, qs, p, journal, D(50), "USD", author="a@example.com")
        await s.commit()
    assert len(await events(maker)) == 1
    [row] = await rows(maker)
    assert (row.status, row.journal_id, row.resolved_by) == ("abbinato", journal.id,
                                                             "a@example.com")


async def test_etoro_portal_move_gets_its_own_row(maker, qs):
    _, pid = await etoro_link(maker, cash=D(1000))
    async with maker() as s:
        p = await s.get(Portfolio, pid)
        journal = await deposit(s, pid, D(200), "USD", author_id="a@example.com",
                                activity=False)
        await tell_portal_move(s, qs, p, journal, D(200), "USD", author="a@example.com")
        await s.commit()
    [row] = await rows(maker)
    assert (row.kind, row.category, row.status, row.broker_id) == (
        "PORTALE", "versamento", "abbinato", f"portale:{journal.id}")
    assert row.ceo_status == "da_avvisare"  # 160 € on 800 €: 20 %
    [ev] = await events(maker)
    assert ev.data["movement_id"] == row.id


async def test_etoro_unexplained_is_told(maker, qs, broker):
    _, pid = await etoro_link(maker)
    env = broker.fake.etoro["real"]
    await run(broker, qs)
    env.credit -= D(40)
    await run(broker, qs)
    await run(broker, qs)
    [ev] = await events(maker)
    assert ev.portfolio_id == pid and ev.data["category"] == "non_spiegato"
    assert ev.data["booked"] is False and D(ev.data["amount_eur"]) == D(-32)


async def test_two_portfolios_one_event_each(maker, qs, broker):
    _, pids = await live_link(maker, portfolios=2)
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(50), "2026-12-10")
    await run(broker, qs)
    assert sorted(e.portfolio_id for e in await events(maker)) == sorted(pids)
    # the account is both portfolios: 160 € → 200 €
    assert {D(e.data["value_before_eur"]) for e in await events(maker)} == {D(160)}


async def test_agents_see_only_their_portfolios_event(maker, qs, broker):
    _, [pid] = await live_link(maker, cash=D(100))
    async with maker() as s:  # a portfolio of no real account (the fake broker is shared)
        other = (await create_portfolio(s, name=f"P-{uuid.uuid4().hex[:8]}",
                                        initial_cash=D(100), base_currency="USD")).id
        await s.commit()
    mine, stranger = await agent_on(maker, pid), await agent_on(maker, other)
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    await run(broker, qs)
    async with maker() as s:
        seen, _ = await list_feed(s, mine)
        unseen, _ = await list_feed(s, stranger)
    assert [i["type"] for i in seen if i["type"] == EVENT] == [EVENT]
    assert [i for i in unseen if i["type"] == EVENT] == []


async def test_valuation_failure_still_tells_without_values(maker, broker):
    from smtrading.engine.quotesource import FakeQuoteSource

    await live_link(maker, cash=D(100))
    no_fx = FakeQuoteSource()
    await seeded(broker, no_fx)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    await run(broker, no_fx)
    [ev] = await events(maker)
    assert ev.data["value_before_eur"] is None and "non disponibile" in ev.summary
    [row] = await rows(maker)
    assert row.status == "registrato" and row.ceo_status is None


# --- the CEO ----------------------------------------------------------------------------


async def test_ceo_issue_once_with_the_text(maker, qs, broker):
    await paperclip(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    async with maker() as s:
        prof = RiskProfile(name=f"R-{uuid.uuid4().hex[:6]}", max_order_notional_eur=D(50),
                           max_position_pct=D(20), max_daily_loss_pct=D(3))
        s.add(prof)
        await s.flush()
        (await s.get(Portfolio, pid)).risk_profile_id = prof.id
        await s.commit()
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(550), "2026-12-09")
    issues = FakeIssues()
    await run(broker, qs, issues)
    [issue] = issues.created
    async with maker() as s:
        name = (await s.get(Portfolio, pid)).name
    assert issue["title"] == f"Versamento di 550 USD sul {name}: capitale da 80 € a 520 €"
    assert issue["assignee"] == "pc-ceo"
    text = issue["description"]
    assert "Non è una richiesta di aprire o chiudere posizioni" in text
    assert "posizione massima: 20% = 104,00 €" in text
    assert "ordine massimo: 50,00 €" in text
    assert "perdita giornaliera: 3% = 15,60 € da domani" in text
    assert "log_decision" in text
    [row] = await rows(maker)
    assert (row.ceo_status, row.ceo_issue_id, row.ceo_issue_identifier) == (
        "avvisato", "uuid-1", "SMT-1")
    await run(broker, qs, issues)
    assert len(issues.created) == 1


async def test_small_movement_no_issue(maker, qs, broker):
    await paperclip(maker)
    await live_link(maker, cash=D(1000))
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(99), "2026-12-09")  # 9.9 %
    issues = FakeIssues()
    await run(broker, qs, issues)
    assert issues.created == []
    assert len(await events(maker)) == 1


async def test_switch_off_no_issue(maker, qs, broker):
    await paperclip(maker)
    await live_link(maker, cash=D(100))
    async with maker() as s:
        assert (await save_settings(s, ceo=False))["ceo"] is False
        await s.commit()
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSW", D(-50), "2026-12-09")
    issues = FakeIssues()
    await run(broker, qs, issues)
    assert issues.created == []
    [row] = await rows(maker)
    assert row.ceo_status == "spento"


async def test_failure_told_once_retried_then_adopted(maker, qs, broker):
    await paperclip(maker)
    await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    issues = FakeIssues()
    issues.fail = "timeout"
    await run(broker, qs, issues)
    await run(broker, qs, issues)
    told = [m for m in await messages(maker) if "CEO" in m.text]
    assert len(told) == 1 and told[0].category == "system"
    [row] = await rows(maker)
    assert row.status == "registrato" and row.ceo_status == "da_avvisare"
    assert row.ceo_attempts == 2 and row.ceo_error == "timeout"
    # the timed-out POST had created it after all: adopted by its title, never a second
    issues.fail = None
    async with maker() as s:
        title = await issue_title(s, await s.get(CashMovement, row.id))
    issues.existing = {title: "SMT-9"}
    await run(broker, qs, issues)
    assert issues.created == []
    [row] = await rows(maker)
    assert (row.ceo_status, row.ceo_issue_identifier) == ("avvisato", "SMT-9")


async def test_paperclip_off_gives_up_quietly(maker, qs, broker):
    await paperclip(maker, enabled=False)
    await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    await run(broker, qs)
    [row] = await rows(maker)
    assert row.ceo_status == "non_inviato" and "Paperclip" in row.ceo_error
    assert [m for m in await messages(maker) if "CEO" in m.text] == []


async def test_wake_ceo_without_due_rows_never_calls_paperclip(maker):
    class Boom:
        def __call__(self, cfg):
            raise AssertionError("called")

    assert await wake_ceo(maker, issues_factory=Boom()) == 0


@pytest.mark.parametrize("agents, expected", [
    ([{"id": "a", "name": "CEO"}], "a"),
    ([{"id": "a", "name": "Capo", "role": "ceo"}, {"id": "b", "name": "PM"}], "a"),
    ([{"id": "a", "name": "Capo", "role": "ceo"}, {"id": "b", "name": "Altro", "role": "ceo"}],
     None),
    ([{"id": "b", "name": "Risk Manager"}], None),
])
def test_find_ceo(agents, expected):
    assert find_ceo(agents) == expected


async def test_link_without_portfolio_tells_nobody(maker, qs, broker):
    await live_link(maker, portfolios=0)
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    await run(broker, qs)
    assert await events(maker) == []
    assert date(2026, 12, 9) == (await rows(maker))[0].day
