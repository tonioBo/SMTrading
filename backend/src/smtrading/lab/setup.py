"""The Laboratorio portfolio (spec 2026-12-05 §5): 20.000 EUR, profile Moderato, out of the totals,
`lab` = true, never linked to a broker. Created once by `smtrading.cli lab-setup` (idempotent)."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import RiskProfile

NAME, CODE, CASH = "Laboratorio", "LAB", Decimal(20000)


async def setup_lab(session: AsyncSession) -> str:
    existing = await session.scalar(select(Portfolio).where(Portfolio.lab.is_(True)))
    if existing is not None:
        return f"Laboratorio già presente: {existing.name} ({existing.code})"
    profile = await session.scalar(select(RiskProfile.id).where(RiskProfile.name.ilike("%Moderato%"))
                                   .order_by(RiskProfile.name).limit(1))
    p = await create_portfolio(session, name=NAME, initial_cash=CASH, author_id="cli",
                               risk_profile_id=profile)
    p.code, p.in_totals, p.lab = CODE, False, True
    await session.flush()
    return f"Laboratorio creato: {p.name} ({p.code}), {CASH} EUR, fuori dai totali"
