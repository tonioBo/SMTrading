"""The Laboratorio's trials (owner 12/12, spec 2026-12-12-lab-portafogli-per-strategia): every lab strategy
«sperimentale» (within the 5 places) has its own hidden portfolio «Laboratorio · LAB-n», 4.000 EUR, base EUR, profile
Moderato, outside the totals and the goals, not exported to Sestante, no broker, no agent. SMTrading alone runs it on
the strategy's nightly signals with the backtester's rules (`lab.prove_job`); the agents never trade it (`lab.rules`).

- opened when the strategy is sperimentale and has no open trial for that sperimentale period (`stato_dal`: when it
  last entered «sperimentale»; a trial ended in that same period is not reopened);
- ended when the strategy is no longer an active sperimentale (new, new_reale, ritirata, respinta: `motivo` = the
  status) or its criteria are stale (`motivo` «stallo»); its positions are then closed at the next open and the
  portfolio archived once flat (`lab.prove_job`).

The portfolio copies the old shared Laboratorio's slippage, timezone and fee rules when it exists (else the Ricerca
notturna's defaults). The caller commits."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.lab.lifecycle import EXPERIMENTAL, LabState
from smtrading.lab.models import LabProva
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import RiskProfile
from smtrading.twins.core import MAX_NAME
from smtrading.twins.setup import copy_fee_rules, free_name

NOME_PREFISSO = "Laboratorio · "
CAPITALE = Decimal(4000)
AUTORE = "laboratorio"
EUR = "EUR"
SLIPPAGE_BPS = 5
STALLO = "stallo"


async def prova_aperta(session: AsyncSession, ref: str) -> LabProva | None:
    return await session.scalar(select(LabProva).where(LabProva.ref == ref, LabProva.finita_at.is_(None)))


async def ultima_prova(session: AsyncSession, ref: str) -> LabProva | None:
    """The open trial of `ref`, else its newest ended one."""
    return await session.scalar(select(LabProva).where(LabProva.ref == ref)
                                .order_by(LabProva.finita_at.is_(None).desc(), LabProva.iniziata_at.desc(),
                                          LabProva.id.desc()).limit(1))


async def portafogli_prova(session: AsyncSession) -> set[uuid.UUID]:
    """Every trial portfolio, archived ones included."""
    return set(await session.scalars(select(LabProva.portfolio_id)))


async def _portafoglio(session: AsyncSession, ref: str) -> Portfolio:
    from smtrading.lab.runner import lab_portfolio
    shared = await lab_portfolio(session)
    profile = await session.scalar(select(RiskProfile.id).where(RiskProfile.name.ilike("%Moderato%"))
                                   .order_by(RiskProfile.name).limit(1))
    p = await create_portfolio(
        session, name=await free_name(session, (NOME_PREFISSO + ref)[:MAX_NAME]), initial_cash=CAPITALE,
        base_currency=EUR, slippage_bps=shared.slippage_bps if shared is not None else SLIPPAGE_BPS,
        timezone=shared.timezone if shared is not None else "Europe/Rome", author_id=AUTORE,
        risk_profile_id=profile)
    p.in_totals = False
    p.neurograph_export = False
    if shared is not None:
        await copy_fee_rules(session, shared, p)
    await session.flush()
    return p


def _in_prova(st: LabState) -> bool:
    return st.status == EXPERIMENTAL and not st.over_cap


async def apri_e_chiudi(session: AsyncSession, now: datetime, states: dict[str, LabState],
                        criteria: dict) -> list[str]:
    """Open and end the trials from the lifecycle (`states`) and the criteria (`criteria[ref].stale`); one Italian
    line per change."""
    out: list[str] = []
    for t in list(await session.scalars(select(LabProva).where(LabProva.finita_at.is_(None))
                                        .order_by(LabProva.id))):
        st = states.get(t.ref)
        crit = criteria.get(t.ref)
        if st is None or not _in_prova(st):
            why = "oltre i posti" if st is not None and st.status == EXPERIMENTAL else (
                st.status if st is not None else "stato sconosciuto")
        elif crit is not None and crit.stale:
            why = STALLO
        else:
            continue
        t.finita_at, t.motivo = now, why
        out.append(f"{t.ref}: prova finita ({why})")
    await session.flush()
    for ref, st in sorted(states.items(), key=lambda kv: kv[0]):
        if not _in_prova(st):
            continue
        dal = st.entered(EXPERIMENTAL) or st.since
        last = await ultima_prova(session, ref)
        if last is not None and (last.finita_at is None or last.stato_dal >= dal):
            continue  # open, or ended in this same sperimentale period (stale): not reopened
        p = await _portafoglio(session, ref)
        session.add(LabProva(ref=ref, portfolio_id=p.id, stato_dal=dal, iniziata_at=now))
        out.append(f"{ref}: prova aperta in «{p.name}»")
    await session.flush()
    return out


__all__ = ["CAPITALE", "NOME_PREFISSO", "STALLO", "apri_e_chiudi", "portafogli_prova", "prova_aperta",
           "ultima_prova"]
