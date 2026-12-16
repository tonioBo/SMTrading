"""K1 (Matteo 15/12): a fired synthetic stop of a real portfolio that cannot be sent waits.

The stops of REA and RIT are synthetic: SMTrading keeps them and, when the price crosses
them, sends a market order to the broker. Before 16/12 a stop fired while the kill switch
was on (it is turned on without canceling the orders by default), the portfolio locked,
the link not armed or disabled, or refused by the live gate before reaching the broker,
was rejected for good: the position stayed without its stop.

Now such a stop is not sent and does not die: it stays watched (`pending`, not handed to
BrokerSync), a critical Telegram alert «stop scattato ma bloccato» goes out at once (one
per order, `live.stop_blocked`), and the stop fires normally once the block is lifted (the
processor sees it through its trigger again). It applies only to a stop (stop, stop limit,
trailing stop) that reduces the position of a portfolio linked to a real-money link: an
opening, a target or a market order is refused as before. A dry run (`dry_run`) keeps its
own behaviour (the payload recorded, the order rejected LIVE_DRY_RUN): nothing real is sent
on such a link by design.
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Activity
from smtrading.brokers.live import LIVE_KINDS
from smtrading.brokers.live.protect import it_number, live_alert
from smtrading.brokers.models import BrokerLink
from smtrading.common.errors import ErrorCode
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.ledger.models import Account, AccountBalance, AccountKind
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.risk.live_checks import SENDABLE_STATES
from smtrading.risk.settings import is_kill_switch_on

log = logging.getLogger(__name__)

ALERT_KIND = "stop_blocked"
STOP_TYPES = (OrderType.stop, OrderType.stop_limit, OrderType.trailing_stop)
LINK_OFF_MESSAGE = "collegamento al broker disattivato"

# why it is blocked, in the alert («… bloccato <reason>»)
REASONS = {
    ErrorCode.KILL_SWITCH_ACTIVE: "dal kill switch",
    ErrorCode.PORTFOLIO_LOCKED: "dal blocco del portafoglio",
    ErrorCode.PORTFOLIO_ARCHIVED: "dal portafoglio archiviato",
    ErrorCode.LIVE_NOT_ARMED: "dal collegamento reale non armato",
}


async def _held(session: AsyncSession, portfolio_id, symbol: str) -> Decimal:
    return await session.scalar(
        select(AccountBalance.balance)
        .join(Account, AccountBalance.account_id == Account.id)
        .where(Account.portfolio_id == portfolio_id, Account.asset == symbol,
               Account.kind == AccountKind.position)
    ) or Decimal(0)


async def real_link(session: AsyncSession, portfolio: Portfolio | None) -> BrokerLink | None:
    """The real-money link of `portfolio`, or None."""
    if portfolio is None or portfolio.broker_link_id is None:
        return None
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    return link if link is not None and link.kind in LIVE_KINDS else None


async def protects_real_position(session: AsyncSession, portfolio: Portfolio | None,
                                 order: Order) -> bool:
    """`order` is a stop (its own type, as placed) closing part of a position of a
    portfolio linked to a real-money link; never a live flatten order."""
    if order.type not in STOP_TYPES or order.live_flatten:
        return False
    if await real_link(session, portfolio) is None:
        return False
    held = await _held(session, portfolio.id, order.symbol)
    return held != 0 and (held > 0) != (order.side == OrderSide.buy)


async def send_block(session: AsyncSession, portfolio: Portfolio | None,
                     order: Order) -> tuple[ErrorCode, str] | None:
    """(code, message) when a fired stop protecting a real position cannot be sent now:
    the portfolio locked or archived, the link disabled or not in a sending state, the
    kill switch on. None otherwise (also for any order this rule does not cover)."""
    if not await protects_real_position(session, portfolio, order):
        return None
    link = await real_link(session, portfolio)
    if portfolio.status == PortfolioStatus.locked:
        return ErrorCode.PORTFOLIO_LOCKED, "portafoglio bloccato"
    if portfolio.status == PortfolioStatus.archived:
        return ErrorCode.PORTFOLIO_ARCHIVED, "portafoglio archiviato"
    if not link.enabled:
        return ErrorCode.PROVIDER_UNAVAILABLE, LINK_OFF_MESSAGE
    if link.live_state not in SENDABLE_STATES:
        return ErrorCode.LIVE_NOT_ARMED, "collegamento reale non armato"
    if await is_kill_switch_on(session):
        return ErrorCode.KILL_SWITCH_ACTIVE, "kill switch attivo"
    return None


def watch_again(order: Order) -> None:
    """Back to the processor as a stop not fired yet: not at the broker, `pending`."""
    order.broker_link_id = None
    order.broker_status = None
    order.broker_sent_at = None
    order.status = OrderStatus.pending
    order.updated_at = datetime.now(UTC)


async def _alerted(session: AsyncSession, order: Order) -> bool:
    return await session.scalar(
        select(Activity.id).where(
            Activity.portfolio_id == order.portfolio_id,  # ix_activity_portfolio_id
            Activity.type == f"live.{ALERT_KIND}",
            Activity.data["order_id"].astext == str(order.id),
        ).limit(1)
    ) is not None


def _reason(code: ErrorCode | str, message: str | None) -> str:
    known = REASONS.get(code)  # an ErrorCode is a str: a stored code finds it too
    if known is not None:
        return known
    return f"da un rifiuto all'invio ({message})" if message else "da un rifiuto all'invio"


async def alert_blocked(session: AsyncSession, order: Order, code: ErrorCode | str,
                        message: str | None) -> bool:
    """The critical «stop scattato ma bloccato» alert, once per order. True when sent."""
    if await _alerted(session, order):
        return False
    portfolio = await session.get(Portfolio, order.portfolio_id)
    what = f"{order.side} {it_number(order.qty)} {order.symbol}".strip()
    stop = it_number(order.stop_price)
    summary = (
        f"Stop {order.symbol} scattato ma bloccato {_reason(code, message)}: ordine non "
        f"inviato ({what}{f', stop {stop}' if stop else ''}). Resta in attesa e parte da "
        "solo appena il blocco viene tolto, se il prezzo è ancora oltre lo stop; fino ad "
        "allora la posizione non è protetta: decidi tu.")
    await live_alert(session, kind=ALERT_KIND, summary=summary,
                     portfolio_id=order.portfolio_id,
                     link_id=portfolio.broker_link_id if portfolio is not None else None,
                     data={"order_id": order.id, "symbol": order.symbol,
                           "code": str(code), "message": message,
                           "stop_price": order.stop_price, "qty": order.qty,
                           "side": order.side})
    log.error("real stop %s on %s fired but blocked (%s %s): not sent, watched again",
              order.id, order.symbol, code, message)
    return True


async def hold(session: AsyncSession, order: Order, code: ErrorCode | str,
               message: str | None) -> None:
    """A fired stop refused before reaching the broker: watched again, alerted once."""
    watch_again(order)
    await alert_blocked(session, order, code, message)
