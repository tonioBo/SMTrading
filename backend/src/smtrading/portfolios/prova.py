"""The hidden test portfolios of the Laboratorio (`lab.prove`) and of the Ricerca notturna (`ricerca.prove_vive`):
one shared way to create them (moved out of `twins.setup` on 15/12, after the twins were retired).

A test portfolio: base EUR, the origin portfolio's slippage and timezone (else the caller's default slippage and
Europe/Rome), outside the totals (`in_totals` false), not exported to Sestante (`neurograph_export` false), no broker
link, no agent, no goal; the origin's active portfolio fee rules copied. The caller commits."""

import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.fees.models import FeeRule, FeeScope
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio

MAX_NAME: int = Portfolio.__table__.c.name.type.length  # 128
EUR = "EUR"
DEFAULT_TIMEZONE = "Europe/Rome"


async def free_name(session: AsyncSession, name: str) -> str:
    """`name`, or `name (2)`, `name (3)`… when taken (e.g. by an archived portfolio)."""
    candidate, n = name, 1
    while await session.scalar(select(Portfolio.id).where(Portfolio.name == candidate)):
        n += 1
        suffix = f" ({n})"
        candidate = name[:MAX_NAME - len(suffix)] + suffix
    return candidate


def _rule_name(rule: FeeRule, original: Portfolio, copy: Portfolio) -> str:
    if rule.name.startswith(original.name):
        name = copy.name + rule.name[len(original.name):]
    else:
        name = f"{copy.name} – {rule.name}"
    return name[:MAX_NAME]


async def copy_fee_rules(session: AsyncSession, original: Portfolio, copy: Portfolio) -> int:
    """Copy `original`'s active portfolio fee rules onto `copy`; how many."""
    n = 0
    for r in await session.scalars(
            select(FeeRule).where(FeeRule.scope == FeeScope.portfolio,
                                  FeeRule.scope_ref == str(original.id),
                                  FeeRule.active.is_(True)).order_by(FeeRule.created_at)):
        session.add(FeeRule(
            name=_rule_name(r, original, copy), scope=FeeScope.portfolio,
            scope_ref=str(copy.id), asset_class=r.asset_class, side=r.side,
            currency=r.currency, fixed=r.fixed, pct=r.pct, min_fee=r.min_fee,
            max_fee=r.max_fee, tiers=r.tiers, fx_pct=r.fx_pct, priority=r.priority,
            active=True))
        n += 1
    return n


async def crea_portafoglio_prova(session: AsyncSession, *, nome: str, capitale: Decimal, origine: Portfolio | None,
                                 slippage_bps: int, risk_profile_id: uuid.UUID | None, autore: str) -> Portfolio:
    """A hidden test portfolio named `nome` (cut to the column, then «(2)»… when taken), flushed."""
    p = await create_portfolio(
        session, name=await free_name(session, nome[:MAX_NAME]), initial_cash=capitale, base_currency=EUR,
        slippage_bps=origine.slippage_bps if origine is not None else slippage_bps,
        timezone=origine.timezone if origine is not None else DEFAULT_TIMEZONE, author_id=autore,
        risk_profile_id=risk_profile_id)
    p.in_totals = False
    p.neurograph_export = False
    if origine is not None:
        await copy_fee_rules(session, origine, p)
    await session.flush()
    return p
