"""The Laboratorio's hard rules, applied by SMTrading whatever the agents' instructions say:

- owner 12/12 (spec 2026-12-12-lab-portafogli-per-strategia): the trial of a sperimentale strategy is run by
  SMTrading alone in its own hidden portfolio (`lab.prove`); so the old shared Laboratorio takes no agent's entry
  any more (kept for its history), a trial portfolio takes no agent's entry, and a sperimentale strategy is entered
  by no agent anywhere;
- a lab strategy enters a portfolio linked to a real account only once it is new_reale (the CEO's request) and the
  owner said yes to it in the portal (owner 12/12 23:20, `consensi.service`); so does a copy of it under another ref: a
  strategy the CEO approved with the Laboratorio's code (type «lab») or naming the LAB-n (`consensi.copie`);
- a LAB ref that is not active (in prova, respinta, ritirata, a 6th sperimentale, unknown)
  enters nowhere: it never falls through to the usual rules;
- the Laboratorio portfolio is never linked to a broker.

Exits (sells, reduce-only) are never checked."""

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.lifecycle import EXPERIMENTAL, is_lab_ref, lab_lifecycle
from smtrading.portfolios.models import Portfolio

LAB_CHIUSO = ("Il vecchio Laboratorio condiviso non prende più nuove entrate: le strategie in sperimentazione le "
              "conduce SMTrading, ognuna nel suo portafoglio nascosto")
PROVA_NASCOSTA = ("Portafoglio di sperimentazione del Laboratorio: lo conduce SMTrading sui segnali notturni, "
                  "nessun agente vi apre posizioni")
EXPERIMENTAL_ONLY_LAB = ("Strategia sperimentale: la sperimentazione la conduce SMTrading nel suo portafoglio nascosto "
                         "«Laboratorio · LAB-n», nessun agente vi apre posizioni")
REAL_AFTER_SECOND_PERIOD = ("Sul conto reale una strategia del Laboratorio solo dopo il secondo "
                            "periodo (stato new_reale) e col sì di Matteo nel portale")
REAL_NEEDS_YES = ("Sul conto reale una strategia del Laboratorio solo col sì di Matteo nel portale: il CEO l'ha chiesta "
                  "(new_reale), il sì non c'è ancora")
NOT_ACTIVE = ("Strategia del Laboratorio non attiva (in attesa della decisione del CEO, respinta, ritirata o "
              "oltre i posti): nessuna nuova entrata")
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
    from smtrading.lab.prove import portafogli_prova
    from smtrading.strategies.attribution import strategy_of_client_order_id
    if portfolio.lab:
        raise _forbidden(LAB_CHIUSO, portfolio_id=portfolio.id)
    if portfolio.id in await portafogli_prova(session):
        raise _forbidden(PROVA_NASCOSTA, portfolio_id=portfolio.id)
    raw = await strategy_of_client_order_id(session, portfolio.id, client_order_id)
    ref = raw.strip().upper() if isinstance(raw, str) else raw
    if not is_lab_ref(ref):
        if ref is not None and not ref.startswith("RIC-") and await _real(session, portfolio):
            await _check_copy(session, portfolio, ref)
        return
    state = (await lab_lifecycle(session)).get(ref or "")
    if state is None or not state.active:
        raise _forbidden(NOT_ACTIVE, strategy=ref, status=state.status if state else "nessuno")
    if state.status == EXPERIMENTAL:
        raise _forbidden(EXPERIMENTAL_ONLY_LAB, strategy=ref)
    if not await _real(session, portfolio):
        return
    if not state.real_asked:
        raise _forbidden(REAL_AFTER_SECOND_PERIOD, strategy=ref, status=state.status)
    from smtrading.consensi import service as consensi
    if not await consensi.ammessa(session, ref):
        raise _forbidden(REAL_NEEDS_YES, strategy=ref, status=state.status)


async def _check_copy(session: AsyncSession, portfolio: Portfolio, ref: str) -> None:
    """``ref`` is not a LAB-n: refused on a real account when it is one under another name, without the yes."""
    from smtrading.consensi import service as consensi
    from smtrading.consensi.copie import definizione
    d = await definizione(session, ref)
    if d is None:
        return
    named = sorted(n for n in d.nomi if is_lab_ref(n))
    if d.tipo == "lab" and not named:
        raise _forbidden(f"{REAL_AFTER_SECOND_PERIOD}: {ref} usa il codice del Laboratorio senza dire quale LAB-n",
                         strategy=ref, portfolio_id=portfolio.id)
    for n in named:
        if not await consensi.ammessa(session, n):
            raise _forbidden(f"{REAL_AFTER_SECOND_PERIOD}: {ref} viene da {n}, che non ha ancora quel sì",
                             strategy=ref, laboratorio=n, portfolio_id=portfolio.id)


def refuse_lab_link(portfolio: Portfolio) -> None:
    if portfolio.lab:
        raise _forbidden(NEVER_LINKED, portfolio_id=portfolio.id)


__all__ = ["check_lab_entry", "refuse_lab_link"]
