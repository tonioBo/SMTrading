"""Names and keys of the twins («Gemelli senza agenti»), shared by every module."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.portfolios.models import Portfolio, PortfolioStatus

SOURCE = "gemello"  # orders.source of a twin's orders
AMBITO = "gemello_senza_agenti"  # the Neurograph export's `ambito` of a twin's rows
NAME_PREFIX = "Gemello · "
JOB = "twins.evaluate"  # job_runs: one evaluation per (twin, market, day)
COID_PREFIX = "gemello"
MAX_COID = 128
MAX_NAME = 128


TWIN_REFUSALS = {
    "broker": "«{name}» è un gemello senza agenti: resta sul broker simulato, non si collega "
              "a nessun conto",
    "totals": "«{name}» è un gemello senza agenti: resta fuori dai totali",
    "agents": "«{name}» è un gemello senza agenti: nessun agente può accedervi",
    "export": "«{name}» è un gemello senza agenti: i suoi dati vanno sempre a Neurograph",
}


def refuse_twin(portfolio: Portfolio | None, what: str, field: str) -> None:
    """FORBIDDEN when `portfolio` is a twin: it never gets a broker link, never enters
    the totals, never gets an agent, always goes to Neurograph (`what`: broker | totals |
    agents | export)."""
    if portfolio is not None and portfolio.twin_of_id is not None:
        raise SMTError(ErrorCode.FORBIDDEN, TWIN_REFUSALS[what].format(name=portfolio.name),
                       {"field": field, "portfolio_id": str(portfolio.id)})


def twin_name(original_name: str) -> str:
    return (NAME_PREFIX + original_name)[:MAX_NAME]


def run_key(twin_id, market: str, day: date) -> str:
    return f"{twin_id}:{market}:{day.isoformat()}"


def coid(day: date, side: str, symbol: str, ref: str) -> str:
    """The client_order_id of a twin's order: one per (day, side, symbol, strategy), so an
    evaluation run again never places it twice. The strategy's ref is last (cut at 128)."""
    return f"{COID_PREFIX}:{day:%Y%m%d}:{side}:{symbol}:{ref}"[:MAX_COID]


def coid_ref(value: str | None) -> str | None:
    """The strategy ref of a twin's client_order_id (possibly cut), None for another one."""
    parts = (value or "").split(":", 4)
    if len(parts) != 5 or parts[0] != COID_PREFIX:
        return None
    return parts[4]


def same_ref(stored: str | None, ref: str, full: str | None) -> bool:
    """Whether `stored` (read back from a client_order_id `full`) names strategy `ref`."""
    if stored is None:
        return False
    if stored == ref:
        return True
    return full is not None and len(full) == MAX_COID and ref.startswith(stored)


async def live_twins(session: AsyncSession) -> list[tuple[Portfolio, Portfolio]]:
    """(twin, original) of every twin that is not archived and whose original is not
    archived, by twin name."""
    out = []
    for twin in await session.scalars(
            select(Portfolio).where(Portfolio.twin_of_id.is_not(None),
                                    Portfolio.status != PortfolioStatus.archived)
            .order_by(Portfolio.name)):
        original = await session.get(Portfolio, twin.twin_of_id)
        if original is not None and original.status != PortfolioStatus.archived:
            out.append((twin, original))
    return out
