"""Owner 09/12, «ora i conti da far apparire ovunque solo quelli reali»: the portal's
general views list only the real-money portfolios (`general_portfolio_ids`). The tests of
those views put their portfolios on a keyless real-money link (nothing real) with this."""

import uuid

import pytest

from smtrading.brokers.models import BrokerLink
from smtrading.portfolios.models import Portfolio


async def link_real_money(session, *portfolio_ids, kind: str = "alpaca_live",
                          live_state: str = "dry_run", name: str | None = None) -> None:
    """Puts `portfolio_ids` on one new keyless real-money link (flushes, never commits);
    their `in_totals` is left as it is."""
    link = BrokerLink(name=name or f"R-{uuid.uuid4().hex[:8]}", kind=kind,
                      live_state=live_state)
    session.add(link)
    await session.flush()
    for pid in portfolio_ids:
        (await session.get(Portfolio, pid if isinstance(pid, uuid.UUID) else uuid.UUID(str(pid)))
         ).broker_link_id = link.id
    await session.flush()


def pre_real_only_river():
    """The river's portfolios before owner 09/12 (counted, Sestante-exported, the
    Laboratorio and the real-money ones; hidden tests and archived ones left out): the
    river's mechanics tests (paths, hops, stories) run on simulated portfolios with it.
    The real-only rule itself: `test_flow_events.test_river_shows_only_the_real_accounts`."""
    from sqlalchemy import or_

    from smtrading.portfolios.models import live_portfolio_ids, real_money_portfolio_ids

    return live_portfolio_ids().where(
        or_(Portfolio.in_totals.is_(True), Portfolio.neurograph_export.is_(True),
            Portfolio.lab.is_(True), Portfolio.id.in_(real_money_portfolio_ids())))


@pytest.fixture
def any_river(monkeypatch):
    """Draw the river over `pre_real_only_river` (import it into a flow test module and
    mark it autouse there with `pytestmark = pytest.mark.usefixtures("any_river")`)."""
    from smtrading.flow import events, story, summary

    monkeypatch.setattr(events, "river_portfolio_ids", pre_real_only_river)
    monkeypatch.setattr(story, "river_portfolio_ids", pre_real_only_river)
    monkeypatch.setattr(summary, "shown_portfolio_ids", pre_real_only_shown)


def pre_real_only_shown():
    """The team-wide lists' portfolios before owner 09/12: counted plus real-money ones."""
    from sqlalchemy import or_

    from smtrading.portfolios.models import live_portfolio_ids, real_money_portfolio_ids

    return live_portfolio_ids().where(or_(
        Portfolio.in_totals.is_(True), Portfolio.id.in_(real_money_portfolio_ids())))
