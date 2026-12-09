"""Owner 09/12, «ora i conti da far apparire ovunque solo quelli reali»: the portal's
general views list only the real-money portfolios (`general_portfolio_ids`). The tests of
those views put their portfolios on a keyless real-money link (nothing real) with this."""

import uuid

from smtrading.brokers.models import BrokerLink
from smtrading.portfolios.models import Portfolio


async def link_real_money(session, *portfolio_ids, kind: str = "alpaca_live",
                          live_state: str = "dry_run") -> None:
    """Puts `portfolio_ids` on one new keyless real-money link (flushes, never commits);
    their `in_totals` is left as it is."""
    link = BrokerLink(name=f"R-{uuid.uuid4().hex[:8]}", kind=kind, live_state=live_state)
    session.add(link)
    await session.flush()
    for pid in portfolio_ids:
        (await session.get(Portfolio, pid if isinstance(pid, uuid.UUID) else uuid.UUID(str(pid)))
         ).broker_link_id = link.id
    await session.flush()
