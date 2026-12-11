"""One-off conversion of an eToro-linked portfolio's cash into the account's USD (owner
decision 11/12/2026, CLI `etoro-cash-to-usd`).

eToro holds the whole account in USD and converts at each trade; since then the fills of
such a portfolio are settled in USD (brokers.sync `SETTLED_KINDS`, execute_fill
`settlement`). The cash booked before in another currency (RIT: the EUR of its deposit)
is converted once with `convert_cash_to_account`: one FX journal, `currency` cash out,
USD cash in at the given `rate` (USD per unit, the operator's: no FX fee), author the
admin, with the reason. Dry run unless `apply`; run again it finds nothing to convert
(idempotent). Refused: a portfolio not linked to an eToro USD account, a rate not > 0,
an empty reason, a negative balance, orders of the portfolio still open at the broker.
"""

from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.brokers.models import BrokerLink
from smtrading.brokers.registry import adapter_class
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import quantize_money
from smtrading.engine.models import OPEN_STATUSES, Order
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, post_journal
from smtrading.portfolios.locks import lock_live_portfolio
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import clean_currency, get_cash_balances

ACCOUNT_CCY = "USD"
REASON_PREFIX = "conversione della cassa nella valuta del conto eToro: "


def _invalid(message: str, field: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


async def _account_currency(link: BrokerLink) -> str | None:
    snap = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
    if snap.get("currency"):
        return str(snap["currency"]).upper()
    try:
        return adapter_class(link.kind).ACCOUNT_CURRENCY
    except SMTError:
        return None


async def resolve_portfolio(session: AsyncSession, ref: str) -> UUID:
    """A portfolio by id, code or name."""
    try:
        pid = UUID(ref)
    except ValueError:
        pid = await session.scalar(select(Portfolio.id).where(
            or_(Portfolio.code == ref, Portfolio.name == ref)))
    if pid is None or await session.get(Portfolio, pid) is None:
        raise SMTError(ErrorCode.NOT_FOUND, "portfolio not found", {"portfolio": ref})
    return pid


async def convert_cash_to_account(
    session: AsyncSession, portfolio_id: UUID, *, currency: str, rate: Decimal,
    reason: str, apply: bool, author_id: str,
) -> dict[str, Any]:
    """{"applied", "portfolio", "currency", "amount", "usd", "rate", "before", "after",
    "journal_id"}: what the conversion does (or did, with `apply`)."""
    from smtrading.brokers.sync import SETTLED_KINDS  # (circular import)

    ccy = clean_currency(currency)
    try:
        ok = rate.is_finite() and rate > 0
    except (InvalidOperation, AttributeError):
        ok = False
    if not ok:
        raise _invalid("il cambio deve essere un numero positivo", "rate")
    text = (reason or "").strip()
    if not text:
        raise _invalid("la motivazione è obbligatoria", "reason")
    if ccy == ACCOUNT_CCY:
        raise _invalid("la cassa è già nella valuta del conto", "currency")
    portfolio = await lock_live_portfolio(session, portfolio_id)
    link = (await session.get(BrokerLink, portfolio.broker_link_id)
            if portfolio.broker_link_id is not None else None)
    if link is None or link.kind not in SETTLED_KINDS \
            or await _account_currency(link) != ACCOUNT_CCY:
        raise _invalid("il portafoglio non è collegato a un conto eToro in USD", "portfolio")
    busy = await session.scalar(select(Order.id).where(
        Order.portfolio_id == portfolio.id, Order.status.in_(OPEN_STATUSES),
        or_(Order.broker_order_id.is_not(None), Order.broker_sent_at.is_not(None))).limit(1))
    if busy is not None:
        raise _invalid("ordini del portafoglio ancora aperti al broker: riprova a ordini "
                       "chiusi", "portfolio")
    before = await get_cash_balances(session, portfolio.id)
    amount = before.get(ccy, Decimal(0))
    if amount < 0:
        raise _invalid(f"cassa in {ccy} negativa: da sistemare a mano", "currency")
    usd = quantize_money(amount * rate, ACCOUNT_CCY)
    out: dict[str, Any] = {
        "applied": False, "portfolio": portfolio.name, "currency": ccy, "amount": amount,
        "usd": usd, "rate": rate, "before": before, "after": before, "journal_id": None,
    }
    if amount == 0:
        out["note"] = f"nessuna cassa in {ccy} da convertire"
        return out
    after = dict(before)
    after[ccy] = Decimal(0)
    after[ACCOUNT_CCY] = after.get(ACCOUNT_CCY, Decimal(0)) + usd
    out["after"] = after
    if not apply:
        out["note"] = "prova: nulla scritto (aggiungi --apply per scrivere)"
        return out

    async def acct(asset: str, kind: AccountKind, system: bool = False) -> UUID:
        from smtrading.ledger.service import get_or_create_account

        return (await get_or_create_account(
            session, portfolio_id=None if system else portfolio.id, asset=asset,
            kind=kind)).id

    journal = await post_journal(
        session, type=JournalType.FX, lines=[
            LineSpec(await acct(ccy, AccountKind.cash), amount.copy_negate()),
            LineSpec(await acct(ccy, AccountKind.system_fx, True), amount),
            LineSpec(await acct(ACCOUNT_CCY, AccountKind.system_fx, True), usd.copy_negate()),
            LineSpec(await acct(ACCOUNT_CCY, AccountKind.cash), usd),
        ],
        author_type="admin", author_id=author_id,
        reason=f"{REASON_PREFIX}{text} (cambio {rate.normalize():f})"[:500])
    out.update(applied=True, journal_id=journal.id,
               after=await get_cash_balances(session, portfolio.id))
    return out
