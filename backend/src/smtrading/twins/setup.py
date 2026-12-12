"""Provisioning of the twins (`python -m smtrading.cli twins-setup`), idempotent: for each
portfolio of the active campaigns (not archived, not a twin itself) without a live twin,
one twin is created; one that has it is listed as already there. Nothing else changes.

A twin: «Gemello · <originale>» (with « (2)», « (3)»… when an archived portfolio already
has that name), the original's value now (the comparison starts both from it: see
`twins.compare`), deposited in the original's base currency (converted from EUR at today's rate when
it is not EUR), the same leverage, margins, slippage, timezone and risk profile; no broker
link (the simulated broker), no code, no agent (`agent_portfolios`), no goal; outside the
totals (`in_totals` false), exported to Sestante (`neurograph_export`, `ambito:
gemello_senza_agenti`); the original's active portfolio fee rules copied (the original's
commissions, so the comparison is net of costs). The caller commits."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.campaigns.models import Campaign, CampaignPortfolio
from smtrading.engine.quotesource import QuoteSource
from smtrading.fees.models import FeeRule, FeeScope
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.twins.compare import twins_of
from smtrading.twins.core import MAX_NAME, twin_name
from smtrading.valuation.service import value_portfolio

ACTIVE = "attiva"
EUR = "EUR"
AUTHOR = "twins-setup"


async def campaign_originals(session: AsyncSession) -> list[tuple[Campaign, Portfolio]]:
    """(campaign, portfolio) of the active campaigns, twins and archived ones left out."""
    rows = (await session.execute(
        select(Campaign, Portfolio)
        .join(CampaignPortfolio, CampaignPortfolio.campaign_id == Campaign.id)
        .join(Portfolio, Portfolio.id == CampaignPortfolio.portfolio_id)
        .where(Campaign.status == ACTIVE, Portfolio.status != PortfolioStatus.archived,
               Portfolio.twin_of_id.is_(None))
        .order_by(Campaign.start_date, Portfolio.name))).all()
    seen, out = set(), []
    for c, p in rows:
        if p.id not in seen:
            seen.add(p.id)
            out.append((c, p))
    return out


async def _free_name(session: AsyncSession, name: str) -> str:
    """`name`, or `name (2)`, `name (3)`… when taken (e.g. by an archived twin)."""
    candidate, n = name, 1
    while await session.scalar(select(Portfolio.id).where(Portfolio.name == candidate)):
        n += 1
        suffix = f" ({n})"
        candidate = name[:MAX_NAME - len(suffix)] + suffix
    return candidate


def _rule_name(rule: FeeRule, original: Portfolio, twin: Portfolio) -> str:
    if rule.name.startswith(original.name):
        name = twin.name + rule.name[len(original.name):]
    else:
        name = f"{twin.name} – {rule.name}"
    return name[:MAX_NAME]


async def _copy_fee_rules(session: AsyncSession, original: Portfolio, twin: Portfolio) -> int:
    n = 0
    for r in await session.scalars(
            select(FeeRule).where(FeeRule.scope == FeeScope.portfolio,
                                  FeeRule.scope_ref == str(original.id),
                                  FeeRule.active.is_(True)).order_by(FeeRule.created_at)):
        session.add(FeeRule(
            name=_rule_name(r, original, twin), scope=FeeScope.portfolio,
            scope_ref=str(twin.id), asset_class=r.asset_class, side=r.side,
            currency=r.currency, fixed=r.fixed, pct=r.pct, min_fee=r.min_fee,
            max_fee=r.max_fee, tiers=r.tiers, fx_pct=r.fx_pct, priority=r.priority,
            active=True))
        n += 1
    return n


async def setup_twins(session: AsyncSession, qs: QuoteSource, *,
                      now: datetime | None = None) -> list[dict[str, Any]]:
    """One line per original: {originale, gemello, esito: creato | già presente,
    capitale, valuta, commissioni copiate, nota}."""
    now = now or datetime.now(UTC)
    pairs = await campaign_originals(session)
    existing = await twins_of(session, [p.id for _, p in pairs])
    out = []
    for campaign, original in pairs:
        twin = existing.get(original.id)
        if twin is not None:
            out.append({"originale": original.name, "gemello": twin.name,
                        "esito": "già presente", "campagna": campaign.name})
            continue
        eur = (await value_portfolio(session, qs, original.id)).equity_raw
        ccy = original.base_currency
        amount = eur if ccy == EUR else eur / await qs.get_fx_rate(ccy, EUR)
        twin = await create_portfolio(
            session, name=await _free_name(session, twin_name(original.name)), initial_cash=twin_cash(amount),
            base_currency=ccy, leverage=original.leverage,
            slippage_bps=original.slippage_bps, timezone=original.timezone,
            author_id=AUTHOR, risk_profile_id=original.risk_profile_id)
        twin.maintenance_margin_pct = original.maintenance_margin_pct
        twin.warning_margin_pct = original.warning_margin_pct
        twin.in_totals = False
        twin.neurograph_export = True
        twin.twin_of_id = original.id
        fees = await _copy_fee_rules(session, original, twin)
        await session.flush()
        out.append({"originale": original.name, "gemello": twin.name, "esito": "creato",
                    "campagna": campaign.name, "capitale": str(twin_cash(amount)),
                    "valuta": ccy, "commissioni copiate": fees, "nota": None})
    return out


copy_fee_rules = _copy_fee_rules  # also the Ricerca notturna's hidden test portfolios
free_name = _free_name


def twin_cash(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"))


def setup_text(rows: list[dict[str, Any]]) -> str:
    """What `twins-setup` prints: one line per original, then a count."""
    if not rows:
        return "Nessun portafoglio in una campagna attiva: nessun gemello creato."
    lines = []
    for r in rows:
        if r["esito"] == "creato":
            line = (f"creato: «{r['gemello']}» da «{r['originale']}» ({r['campagna']}), "
                    f"capitale {r['capitale']} {r['valuta']}, regole di commissione "
                    f"copiate: {r['commissioni copiate']}")
            if r.get("nota"):
                line += f" — {r['nota']}"
        else:
            line = f"già presente: «{r['gemello']}» per «{r['originale']}»"
        lines.append(line)
    made = sum(1 for r in rows if r["esito"] == "creato")
    lines.append(f"Gemelli creati: {made}, già presenti: {len(rows) - made}.")
    return "\n".join(lines)
