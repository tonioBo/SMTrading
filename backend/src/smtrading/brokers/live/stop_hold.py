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
trailing stop) that reduces the position of a portfolio linked to a real-money link, and
since 16/12 (Matteo) to a synthetic target (a limit exit, «obiettivo», alert «obiettivo
scattato ma bloccato», `live.target_blocked`): an opening or a market order is refused as
before.

Also 16/12 (Matteo): such a stop or target that the BROKER refuses after the send (at
placement or when read back) raises a critical alert at once, once per order: «stop
rifiutato dal broker» (`live.stop_rejected`) or «obiettivo rifiutato dal broker»
(`live.target_rejected`). The order stays rejected (the broker said no): decided by hand. A dry run (`dry_run`) keeps its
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
TARGET_ALERT_KIND = "target_blocked"
REJECTED_KIND = "stop_rejected"
TARGET_REJECTED_KIND = "target_rejected"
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


def _is_target(order: Order) -> bool:
    """A synthetic limit: a target kept by SMTrading (16/12, Matteo)."""
    return order.type == OrderType.limit and bool(order.synthetic)


def _words(order: Order) -> tuple[str, str, str, Decimal | None]:
    """(Word for the alert, price label, label with its article, price) of a stop or a
    target."""
    if _is_target(order):
        return "Obiettivo", "obiettivo", "l'obiettivo", order.limit_price
    return "Stop", "stop", "lo stop", order.stop_price


async def real_link(session: AsyncSession, portfolio: Portfolio | None) -> BrokerLink | None:
    """The real-money link of `portfolio`, or None."""
    if portfolio is None or portfolio.broker_link_id is None:
        return None
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    return link if link is not None and link.kind in LIVE_KINDS else None


async def protects_real_position(session: AsyncSession, portfolio: Portfolio | None,
                                 order: Order) -> bool:
    """`order` is a stop (its own type, as placed) or a synthetic target (limit) closing
    part of a position of a portfolio linked to a real-money link; never a live flatten
    order."""
    if order.live_flatten or not (order.type in STOP_TYPES or _is_target(order)):
        return False
    if await real_link(session, portfolio) is None:
        return False
    held = await _held(session, portfolio.id, order.symbol)
    return held != 0 and (held > 0) != (order.side == OrderSide.buy)


async def send_block(session: AsyncSession, portfolio: Portfolio | None,
                     order: Order) -> tuple[ErrorCode, str] | None:
    """(code, message) when a fired stop or target protecting a real position cannot be
    sent now:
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
    """Back to the processor as an exit not fired yet: not at the broker, `pending`."""
    order.broker_link_id = None
    order.broker_status = None
    order.broker_sent_at = None
    order.status = OrderStatus.pending
    order.updated_at = datetime.now(UTC)


async def _alerted(session: AsyncSession, order: Order, kind: str) -> bool:
    return await session.scalar(
        select(Activity.id).where(
            Activity.portfolio_id == order.portfolio_id,  # ix_activity_portfolio_id
            Activity.type == f"live.{kind}",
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
    """The critical «stop (obiettivo) scattato ma bloccato» alert, once per order. True
    when sent."""
    kind = TARGET_ALERT_KIND if _is_target(order) else ALERT_KIND
    if await _alerted(session, order, kind):
        return False
    portfolio = await session.get(Portfolio, order.portfolio_id)
    word, label, the_label, level = _words(order)
    what = f"{order.side} {it_number(order.qty)} {order.symbol}".strip()
    price = it_number(level)
    summary = (
        f"{word} {order.symbol} scattato ma bloccato {_reason(code, message)}: ordine non "
        f"inviato ({what}{f', {label} {price}' if price else ''}). Resta in attesa e parte "
        f"da solo appena il blocco viene tolto, se il prezzo è ancora oltre {the_label}; "
        "fino ad allora la posizione non è protetta: decidi tu.")
    await live_alert(session, kind=kind, summary=summary,
                     portfolio_id=order.portfolio_id,
                     link_id=portfolio.broker_link_id if portfolio is not None else None,
                     data={"order_id": order.id, "symbol": order.symbol,
                           "code": str(code), "message": message,
                           "stop_price": order.stop_price, "limit_price": order.limit_price,
                           "qty": order.qty, "side": order.side})
    log.error("real %s %s on %s fired but blocked (%s %s): not sent, watched again",
              label, order.id, order.symbol, code, message)
    return True


async def alert_rejected(session: AsyncSession, order: Order, message: str | None, *,
                         rest: Order | None = None) -> bool:
    """16/12 (Matteo): the BROKER refused a stop or a synthetic target protecting a real
    position after the send: a critical alert at once, once per order. `rest`: the new
    order K3 put on the rest of a partial fill (`protect_rest`, called first), None when
    none was put. True when sent; False for any other order or when already alerted."""
    portfolio = await session.get(Portfolio, order.portfolio_id)
    if not await protects_real_position(session, portfolio, order):
        return False
    kind = TARGET_REJECTED_KIND if _is_target(order) else REJECTED_KIND
    if await _alerted(session, order, kind):
        return False
    word, label, the_label, level = _words(order)
    what = f"{order.side} {it_number(order.qty)} {order.symbol}".strip()
    price = it_number(level)
    filled = order.filled_qty or Decimal(0)
    part = f" Eseguito in parte ({it_number(filled)})" if filled > 0 else ""
    if rest is not None:  # K3 put a new one on the rest: said only when it really did
        part += f": rimesso {the_label} sul resto ({it_number(rest.qty)})."
    else:
        if filled > 0:
            part += f": sul resto NON è stato rimesso {the_label}."
        part += " La posizione resta senza questa protezione."
    summary = (
        f"{word} {order.symbol} rifiutato dal broker"
        f"{f' ({message})' if message else ''}: {what}"
        f"{f', {label} {price}' if price else ''} non eseguito.{part} Decidi tu.")
    await live_alert(session, kind=kind, summary=summary,
                     portfolio_id=order.portfolio_id,
                     link_id=portfolio.broker_link_id,
                     data={"order_id": order.id, "symbol": order.symbol,
                           "message": message, "stop_price": order.stop_price,
                           "limit_price": order.limit_price, "qty": order.qty,
                           "filled_qty": filled, "side": order.side,
                           "rest_order_id": rest.id if rest is not None else None})
    log.error("real %s %s on %s refused by the broker: %s", label, order.id, order.symbol,
              message)
    return True


async def hold(session: AsyncSession, order: Order, code: ErrorCode | str,
               message: str | None) -> None:
    """A fired stop or target refused before reaching the broker: watched again, alerted
    once."""
    watch_again(order)
    await alert_blocked(session, order, code, message)
