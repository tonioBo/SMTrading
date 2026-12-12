"""The live test of the candidates: admissions to the hidden test portfolios.

At every pass of the worker job: the candidates `in_attesa` for more than SCADENZA_ATTESA_GIORNI days expire
(`scaduta`); then, best Deflated Sharpe first, candidates are admitted while fewer than MAX_IN_PROVA are `in_prova` and fewer than MAX_SETTIMANA were admitted this Rome ISO
week (Monday to Sunday). A proposal no longer holds a slot (its portfolio keeps trading for the second period).

The test portfolio, like the twins': «Ricerca · <nome>», 4.000 EUR, the origin portfolio's slippage, timezone and risk
profile and its active fee rules copied; no broker link, no agent, no goal; outside the totals and not exported to
Sestante (a hidden test portfolio, `portfolios.models.hidden_portfolio_ids`). The caller commits."""

from datetime import datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.backtest import strategies
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.ricerca import soglie
from smtrading.ricerca.models import IN_ATTESA, IN_PROVA, SCADUTA, RicercaCandidata
from smtrading.twins.core import MAX_NAME
from smtrading.twins.evaluate import Plan
from smtrading.twins.setup import copy_fee_rules, free_name

NOME_PREFISSO = "Ricerca · "
AUTORE = "ricerca-notturna"
EUR = "EUR"


def inizio_settimana(now: datetime) -> datetime:
    """Monday 00:00 Rome of `now`'s week."""
    local = now.astimezone(soglie.ROMA)
    monday = local.date() - timedelta(days=local.weekday())
    return datetime.combine(monday, time(0, 0), tzinfo=soglie.ROMA)


def piano(c: RicercaCandidata) -> Plan:
    return Plan(ref=c.ref, name=c.nome, type=c.strategia,
                params=strategies.validate_params(c.strategia, c.params), symbols=tuple(c.simboli))


async def _portafoglio(session: AsyncSession, c: RicercaCandidata) -> Portfolio:
    origin = await session.get(Portfolio, c.origine_id) if c.origine_id else None
    p = await create_portfolio(
        session, name=await free_name(session, (NOME_PREFISSO + c.nome)[:MAX_NAME]),
        initial_cash=Decimal(soglie.CAPITALE), base_currency=EUR,
        slippage_bps=origin.slippage_bps if origin is not None else soglie.SLIPPAGE_BPS,
        timezone=origin.timezone if origin is not None else "Europe/Rome", author_id=AUTORE,
        risk_profile_id=origin.risk_profile_id if origin is not None else None)
    p.in_totals = False
    p.neurograph_export = False
    if origin is not None:
        await copy_fee_rules(session, origin, p)
    await session.flush()
    return p


async def ammetti(session: AsyncSession, now: datetime) -> list[RicercaCandidata]:
    """Expire the old waiting ones, admit within the caps; the admitted candidates."""
    for c in await session.scalars(select(RicercaCandidata).where(
            RicercaCandidata.stato == IN_ATTESA,
            RicercaCandidata.in_attesa_dal < now - timedelta(days=soglie.SCADENZA_ATTESA_GIORNI))):
        c.stato, c.chiusa_at, c.aggiornata_at = SCADUTA, now, now
        c.motivo = f"scaduta: {soglie.SCADENZA_ATTESA_GIORNI} giorni in lista d'attesa"
    running = await session.scalar(select(func.count()).select_from(RicercaCandidata).where(
        RicercaCandidata.stato == IN_PROVA)) or 0
    week = await session.scalar(select(func.count()).select_from(RicercaCandidata).where(
        RicercaCandidata.in_prova_dal >= inizio_settimana(now),
        RicercaCandidata.in_prova_dal <= now)) or 0
    free = min(soglie.MAX_IN_PROVA - running, soglie.MAX_SETTIMANA - week)
    if free <= 0:
        await session.flush()
        return []
    out = []
    for c in await session.scalars(select(RicercaCandidata).where(RicercaCandidata.stato == IN_ATTESA)
                                   .order_by(RicercaCandidata.dsr.desc(), RicercaCandidata.id).limit(free)):
        p = await _portafoglio(session, c)
        c.portafoglio_id, c.stato, c.in_prova_dal, c.aggiornata_at = p.id, IN_PROVA, now, now
        out.append(c)
    await session.flush()
    return out
