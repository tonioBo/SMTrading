"""«Commissione manuale del broker» (owner decision, 08/12): an admin books by hand a
broker fee the sync missed (the case: eToro's close fee of the RIT ENEL.MI mini-test,
filled with fee 0, so the real portfolio was overstated by 1 USD).

`book_manual_fee` posts, in the caller's transaction, under the portfolio's lock:

- one FEE journal out of the portfolio's cash in the fee's currency into system_fees
  (a cost: the P&L drops, unlike a withdrawal), author the admin, reason
  «commissione manuale del broker: <motivazione>», with the order and its last fill when
  an order of the portfolio is given (the «Strategie» costs count it);
- when that cash does not cover the fee, first one FX journal converting the missing
  part from the portfolio's base currency, with the FX fee of its fee rule, exactly as
  the execution funds a fill's fee in another currency (`_plan_funding`, no margin
  loan: not enough cash at all is refused). The rule: the order's instrument and side,
  or without an order the equities of the fee's currency (USD: US, else EU), sell side.

Refused: an amount ≤ 0 or over MAX_AMOUNT in its currency, an empty reason, an order of
another portfolio, an archived portfolio (PORTFOLIO_ARCHIVED). The route (admin only)
adds the step-up TOTP for a real-money portfolio, the idempotency key and the audit.
"""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.execution import _Accounts, _fx_lines, _plan_funding
from smtrading.engine.models import Fill, Order, OrderSide
from smtrading.engine.quotesource import QuoteSource
from smtrading.fees.resolver import load_rules, resolve_rule
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import AccountKind, Journal, JournalType
from smtrading.ledger.service import LineSpec, post_journal
from smtrading.portfolios.locks import lock_live_portfolio
from smtrading.portfolios.service import _clean_amount

MAX_AMOUNT = Decimal(50)  # in the fee's currency: a broker fee, never a cash move
REASON_PREFIX = "commissione manuale del broker: "


def _invalid(message: str, field: str, **details) -> SMTError:
    return SMTError(ErrorCode.INVALID_AMOUNT if field == "amount" else ErrorCode.INVALID_ORDER,
                    message, {"field": field, **{k: str(v) for k, v in details.items()}})


async def book_manual_fee(
    session: AsyncSession, qs: QuoteSource, portfolio_id: UUID, *, amount: Decimal,
    currency: str, reason: str, order_id: UUID | None, author_id: str,
) -> list[Journal]:
    """The journals posted (FX first when a conversion was needed, then FEE)."""
    value, ccy = _clean_amount(amount, currency)
    if value <= 0:
        raise _invalid("l'importo deve essere positivo", "amount", amount=amount)
    if value > MAX_AMOUNT:
        raise _invalid(f"una commissione del broker oltre {MAX_AMOUNT} {ccy} non è "
                       "plausibile", "amount", amount=amount, max=MAX_AMOUNT)
    text = (reason or "").strip()
    if not text:
        raise _invalid("la motivazione è obbligatoria", "reason")
    portfolio = await lock_live_portfolio(session, portfolio_id)
    order, fill_id = None, None
    if order_id is not None:
        order = await session.get(Order, order_id)
        if order is None or order.portfolio_id != portfolio.id:
            raise SMTError(ErrorCode.NOT_FOUND, "ordine non trovato in questo portafoglio",
                           {"field": "order_id", "order_id": str(order_id)})
        fill_id = await session.scalar(
            select(Fill.id).where(Fill.order_id == order.id)
            .order_by(Fill.created_at.desc(), Fill.id.desc()).limit(1))

    accts = _Accounts(session, portfolio.id)
    journals: list[Journal] = []
    post = {"author_type": "admin", "author_id": author_id,
            "order_id": order.id if order else None, "fill_id": fill_id}
    if await accts.balance(ccy, AccountKind.cash) < value:
        if order is not None:
            asset_class = await session.scalar(
                select(Instrument.asset_class).where(Instrument.symbol == order.symbol))
            side = str(order.side)
        else:
            asset_class, side = None, str(OrderSide.sell)
        if asset_class is None:
            asset_class = AssetClass.us_equity if ccy == "USD" else AssetClass.eu_equity
        rule = resolve_rule(await load_rules(session), portfolio_id=portfolio.id,
                            asset_class=asset_class, side=side)
        legs, _ = await _plan_funding(
            qs, accts, rule=rule, base=portfolio.base_currency, may_borrow=False,
            other_sources=[], needs={ccy: value}, incoming={})
        if legs:
            journals.append(await post_journal(
                session, type=JournalType.FX, lines=await _fx_lines(accts, legs),
                reason=f"cambio per la {REASON_PREFIX}{text}"[:500], **post))
    journals.append(await post_journal(
        session, type=JournalType.FEE,
        lines=[LineSpec(await accts.id(ccy, AccountKind.cash), value.copy_negate()),
               LineSpec(await accts.id(ccy, AccountKind.system_fees, system=True), value)],
        reason=f"{REASON_PREFIX}{text}"[:500], **post))
    return journals
