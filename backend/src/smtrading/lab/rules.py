"""The Laboratorio's hard rules, applied by SMTrading whatever the agents' instructions say:

- the Laboratorio portfolio takes agents' entries only from lab strategies that are active
  (sperimentale within the 5 places, new, new_reale);
- a sperimentale strategy enters nowhere else;
- a lab strategy enters a portfolio linked to a real account only once it is new_reale;
- a LAB ref that is not active (in prova, respinta, ritirata, a 6th sperimentale, unknown)
  enters nowhere: it never falls through to the usual rules;
- the Laboratorio portfolio is never linked to a broker.

Exits (sells, reduce-only) are never checked."""

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.lifecycle import EXPERIMENTAL, is_lab_ref, lab_lifecycle
from smtrading.portfolios.models import Portfolio

LAB_ONLY = "Nel Laboratorio solo strategie sperimentali attive (LAB-n approvate dal CEO)"
EXPERIMENTAL_ONLY_LAB = "Strategia sperimentale: solo nel Laboratorio"
REAL_AFTER_SECOND_PERIOD = ("Sul conto reale una strategia del Laboratorio solo dopo il secondo "
                            "periodo (stato new_reale)")
NOT_ACTIVE = ("Strategia del Laboratorio non attiva (in prova, respinta, ritirata o oltre i "
              "posti): nessuna nuova entrata")
NEVER_LINKED = "Il Laboratorio non si collega mai a un conto"


def _forbidden(message: str, **details) -> SMTError:
    return SMTError(ErrorCode.FORBIDDEN, message, {k: str(v) for k, v in details.items()})


async def _real(session: AsyncSession, portfolio: Portfolio) -> bool:
    if portfolio.broker_link_id is None:
        return False
    from smtrading.brokers.models import BrokerLink
    from smtrading.brokers.service import LIVE_KINDS
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    return link is not None and link.kind in LIVE_KINDS


async def check_lab_entry(session: AsyncSession, portfolio: Portfolio,
                          client_order_id: str | None) -> None:
    """An agent's entry (buy, not reduce-only) on ``portfolio``."""
    from smtrading.strategies.attribution import strategy_of_client_order_id
    raw = await strategy_of_client_order_id(session, portfolio.id, client_order_id)
    ref = raw.strip().upper() if isinstance(raw, str) else raw
    lab_ref = is_lab_ref(ref)
    if not portfolio.lab and not lab_ref:
        return
    state = (await lab_lifecycle(session)).get(ref or "") if lab_ref else None
    if portfolio.lab:
        if state is None or not state.active:
            raise _forbidden(LAB_ONLY, strategy=ref or "sconosciuta",
                             status=state.status if state else "nessuno")
        return
    if state is None or not state.active:
        raise _forbidden(NOT_ACTIVE, strategy=ref, status=state.status if state else "nessuno")
    if state.status == EXPERIMENTAL:
        raise _forbidden(EXPERIMENTAL_ONLY_LAB, strategy=ref)
    if not state.real_ok and await _real(session, portfolio):
        raise _forbidden(REAL_AFTER_SECOND_PERIOD, strategy=ref, status=state.status)


def refuse_lab_link(portfolio: Portfolio) -> None:
    if portfolio.lab:
        raise _forbidden(NEVER_LINKED, portfolio_id=portfolio.id)


__all__ = ["check_lab_entry", "refuse_lab_link"]
