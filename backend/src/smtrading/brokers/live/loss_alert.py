"""The daily loss alert of a real-money portfolio (owner decision of 08/12/2026).

When `risk.daily_loss.check_daily_loss` sets a portfolio linked to a live broker
(`LIVE_KINDS`) reduce-only for its daily loss, a critical `live.daily_loss` activity is
recorded: the Telegram planner queues it at once (never in the night digest) and the
sender rings for it in the quiet hours too (`telegram.outbox.LOUD_LIVE_HEADS`). The text
(`protect.render_live_activity`) carries the loss today in EUR and in % of the day-open
equity, the limit, the open positions with their unrealized P&L in EUR and the sentence
«Aperture bloccate fino a mezzanotte; le posizioni aperte restano: decidi tu.».

One alert per portfolio per local day (the portfolio's timezone): an admin unlock followed
by a new breach the same day records no second one. Nothing is ever closed here.
"""

import uuid
from datetime import datetime
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Activity
from smtrading.brokers.live import LIVE_KINDS
from smtrading.brokers.live.protect import it_number, live_alert
from smtrading.brokers.models import BrokerLink
from smtrading.portfolios.models import Portfolio
from smtrading.valuation.service import PortfolioValuation

ALERT_TYPE = "live.daily_loss"
_PREC = 60


async def live_link_id(session: AsyncSession, portfolio: Portfolio) -> uuid.UUID | None:
    """The portfolio's broker link when it moves real money, else None."""
    if portfolio.broker_link_id is None:
        return None
    kind = await session.scalar(
        select(BrokerLink.kind).where(BrokerLink.id == portfolio.broker_link_id))
    return portfolio.broker_link_id if kind in LIVE_KINDS else None


def _positions(valuation: PortfolioValuation) -> list[dict]:
    """The open positions, worst unrealized P&L (EUR) first."""
    rows = [
        {"symbol": p.symbol, "qty": p.qty, "unrealized_pnl_eur": p.unrealized_pnl_eur,
         "unrealized_pnl": p.unrealized_pnl, "currency": p.currency, "stale": p.stale}
        for p in valuation.positions if p.qty != 0
    ]
    return sorted(rows, key=lambda r: (r["unrealized_pnl_eur"], r["symbol"]))


def _pct(part: Decimal, whole: Decimal) -> Decimal | None:
    if whole <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = _PREC
        return (part * 100 / whole).quantize(Decimal("0.01"))


async def alert_daily_loss(
    session: AsyncSession, portfolio: Portfolio, valuation: PortfolioValuation, *,
    now: datetime, day_open_equity_eur: Decimal, loss_eur: Decimal, limit_eur: Decimal,
    until: datetime,
) -> bool:
    """Records the `live.daily_loss` alert of a real-money portfolio that has just reached
    its daily loss limit. True when the portfolio has its alert for the local day (recorded
    now or earlier today); False for a portfolio not linked to a live broker."""
    link_id = await live_link_id(session, portfolio)
    if link_id is None:
        return False
    day = now.astimezone(ZoneInfo(portfolio.timezone)).date().isoformat()
    told = await session.scalar(
        select(Activity.id).where(
            Activity.type == ALERT_TYPE, Activity.portfolio_id == portfolio.id,
            Activity.data["day"].astext == day,
        ).limit(1))
    if told is not None:
        return True
    loss_pct = _pct(loss_eur, day_open_equity_eur)
    data = {
        "day": day, "loss_eur": loss_eur.quantize(Decimal("0.01")), "loss_pct": loss_pct,
        "limit_eur": limit_eur.quantize(Decimal("0.01")),
        "limit_pct": _pct(limit_eur, day_open_equity_eur),
        "limit_used_pct": _pct(loss_eur, limit_eur),
        "day_open_equity_eur": day_open_equity_eur, "equity_eur": valuation.equity_eur,
        "reduce_only_until": until, "positions": _positions(valuation),
    }
    summary = (f"Perdita giornaliera di {it_number(data['loss_eur'])} €"
               + (f" ({it_number(loss_pct)}%)" if loss_pct is not None else "")
               + f", limite {it_number(data['limit_eur'])} €: aperture bloccate fino a"
               " mezzanotte, posizioni aperte lasciate a te")
    await live_alert(session, kind="daily_loss", summary=summary,
                     portfolio_id=portfolio.id, link_id=link_id, data=data)
    return True
