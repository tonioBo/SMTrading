"""The real-account gate of the Ricerca notturna's strategies, applied by SMTrading whatever the agents' instructions
say. An agent's entry (a buy, not reduce-only) on a portfolio linked to a real account is refused until the owner said
yes to that candidate in the portal (owner decision 12/12 23:20; `consensi.service`: possible only once the second
period is passed, it ends with the CEO's approval):

- for its RIC ref; unknown RIC refs never;
- for any other ref that is that candidate under another name (`copia`): the approved strategy it tunes, adopted with
  a «modificata» (owner 12/12: a tuning goes through the same two periods as a new strategy), or any strategy the CEO
  approved after the candidate was found, with the same type, parameters and at least one of its symbols, or naming
  the candidate.

Simulated portfolios: no check here, the CEO decides. Exits are never checked."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.backtest import strategies
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi import service as consensi
from smtrading.consensi.copie import Definizione, definizione
from smtrading.lab.rules import _real
from smtrading.portfolios.models import Portfolio
from smtrading.ricerca.models import PROPOSTA, VIVE, RicercaCandidata
from smtrading.signals.service import APPROVALS, EXECUTION_KEYS, strategy_states

REALE_COL_SI = ("Sul conto reale una strategia della Ricerca notturna solo dopo il secondo periodo e col sì di Matteo "
                "nel portale")
DIVERSA = "il CEO l'ha approvata con regole o simboli diversi da quelli provati"


def _norm(strategia: str, params: dict | None) -> dict | None:
    if not isinstance(params, dict):
        return None
    try:
        return strategies.validate_params(strategia, {k: v for k, v in params.items() if k not in EXECUTION_KEYS})
    except SMTError:
        return None


def _stesse_regole(c: RicercaCandidata, d: Definizione) -> bool:
    if not d.params or d.tipo not in (None, c.strategia):
        return False
    mine = _norm(c.strategia, d.params)
    return mine is not None and mine == _norm(c.strategia, c.params)


def _corrisponde(c: RicercaCandidata, d: Definizione) -> bool:
    """`d` is the candidate `c` under its ref. The Ricerca works on daily bars only."""
    if c.ref in d.nomi:
        return True
    if d.dal is not None and c.in_attesa_dal is not None and d.dal < c.in_attesa_dal:
        return False  # decided before the candidate was found
    if not _stesse_regole(c, d):
        return False
    return c.genitore_ref == d.ref or (
        (d.timeframe or "1d").lower() == "1d" and (not d.simboli or bool(set(d.simboli) & set(c.simboli or []))))


async def adottata(session: AsyncSession, ref: str) -> RicercaCandidata | None:
    """The live candidate tuning `ref` that the CEO's current approval of `ref` adopts; None otherwise."""
    cands = list(await session.scalars(select(RicercaCandidata).where(
        RicercaCandidata.genitore_ref == ref, RicercaCandidata.stato.in_(VIVE))
        .order_by(RicercaCandidata.id.desc())))
    if not cands:
        return None
    st = (await strategy_states(session)).get(ref)
    d = await definizione(session, ref) if st is not None and st.status in APPROVALS else None
    return next((c for c in cands if _corrisponde(c, d)), None) if d is not None else None


async def corrispondenti(session: AsyncSession, d: Definizione) -> list[RicercaCandidata]:
    """The candidates `d` is, under its ref; the newest first."""
    return [c for c in await session.scalars(select(RicercaCandidata).order_by(RicercaCandidata.id.desc()))
            if _corrisponde(c, d)]


async def copia(session: AsyncSession, ref: str) -> RicercaCandidata | None:
    """The candidate without the owner's yes that `ref` is a copy of; None when it copies none, or only the rules of a
    candidate he admitted."""
    d = await definizione(session, ref)
    if d is None:
        return None
    found = await corrispondenti(session, d)
    ok = [c for c in found if await consensi.ammessa(session, c.ref)]
    return next((c for c in found if c not in ok and not any(
        x.strategia == c.strategia and set(x.simboli) == set(c.simboli)
        and _norm(x.strategia, x.params) == _norm(c.strategia, c.params) for x in ok)), None)


async def non_approvata(session: AsyncSession, c: RicercaCandidata) -> str | None:
    """Why the candidate, as it was tested, has no CEO approval in force (Italian); None when it has."""
    if c.stato != PROPOSTA:
        return f"è «{c.stato.replace('_', ' ')}», non una proposta approvata"
    if c.approvata_at is None:
        return "il CEO non l'ha ancora approvata"
    st = (await strategy_states(session)).get(c.ref)
    if st is None:
        found = await adottata(session, c.genitore_ref) if c.genitore_ref else None
        return None if found is not None and found.id == c.id else "il CEO non la approva più"
    if st.status not in APPROVALS:
        return f"il CEO non la approva più ({st.status})"
    d = await definizione(session, c.ref)
    if d is not None and ((d.params and not _stesse_regole(c, d)) or not set(d.simboli) <= set(c.simboli or [])):
        return DIVERSA
    return None


async def check_ricerca_entry(session: AsyncSession, portfolio: Portfolio, client_order_id: str | None) -> None:
    from smtrading.lab.lifecycle import is_lab_ref
    from smtrading.strategies.attribution import strategy_of_client_order_id
    raw = await strategy_of_client_order_id(session, portfolio.id, client_order_id)
    ref = raw.strip().upper() if isinstance(raw, str) else None
    if ref is None or is_lab_ref(ref) or not await _real(session, portfolio):
        return
    if consensi.RIC.fullmatch(ref):
        if not await consensi.ammessa(session, ref):
            raise SMTError(ErrorCode.FORBIDDEN, REALE_COL_SI, {"strategy": ref, "portfolio_id": str(portfolio.id)})
        return
    c = await copia(session, ref)
    if c is not None:
        raise SMTError(ErrorCode.FORBIDDEN,
                       f"{REALE_COL_SI}: {ref} segue le regole di {c.ref}, che non ha ancora quel sì",
                       {"strategy": ref, "ricerca": c.ref, "portfolio_id": str(portfolio.id)})
