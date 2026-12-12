"""The real-account gate of the Ricerca notturna's strategies (RIC-n), applied by SMTrading whatever the agents'
instructions say: an agent's entry (a buy, not reduce-only) of a RIC ref on a portfolio linked to a real account only
once the candidate passed its second period (`reale_dal`, set by `giudizio`); unknown RIC refs never. Simulated
portfolios: no check here (the CEO's approval is what the agents follow). Exits are never checked."""

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.rules import _real
from smtrading.portfolios.models import Portfolio
from smtrading.ricerca.models import RicercaCandidata

RIC_REF = re.compile(r"^RIC-\d+$")
REALE_DOPO_SECONDO_PERIODO = "Sul conto reale una strategia della Ricerca notturna solo dopo il secondo periodo"


async def check_ricerca_entry(session: AsyncSession, portfolio: Portfolio, client_order_id: str | None) -> None:
    from smtrading.strategies.attribution import strategy_of_client_order_id
    raw = await strategy_of_client_order_id(session, portfolio.id, client_order_id)
    ref = raw.strip().upper() if isinstance(raw, str) else None
    if ref is None or not RIC_REF.match(ref):
        return
    if not await _real(session, portfolio):
        return
    reale = await session.scalar(select(RicercaCandidata.reale_dal).where(RicercaCandidata.ref == ref))
    if reale is None:
        raise SMTError(ErrorCode.FORBIDDEN, REALE_DOPO_SECONDO_PERIODO,
                       {"strategy": ref, "portfolio_id": str(portfolio.id)})
