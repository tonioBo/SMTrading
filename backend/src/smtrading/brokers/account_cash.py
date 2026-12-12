"""One-off conversion of an eToro-linked portfolio's cash into the account's USD (owner
decision 11/12/2026, CLI `etoro-cash-to-usd`).

eToro holds the whole account in USD and converts at each trade; since then the fills of
such a portfolio are settled in USD (brokers.sync `SETTLED_KINDS`, execute_fill
`settlement`). The cash booked before in another currency (RIT: the EUR of its deposit)
is converted once with `convert_cash_to_account`, in one transaction:

- one FX journal, `currency` cash out, USD cash in at the given `rate` (USD per unit, the
  operator's: no FX fee), author the admin, with the reason;
- with `correction`, one DEPOSIT journal of that many USD (what eToro received and the
  ledger lacks), same reason;
- the link's cash-movement watch reset (baseline and pending gap cleared, outcome
  REBASE_PENDING): the next read takes the new difference as its reference silently
  (brokers.cash_movements), so the conversion is never told as an unexplained move.

A dry run unless `apply`: it prints the balances before and after and, from the link's
last account snapshot, the broker's cash, ours after and the difference left, so the
operator can pick the rate and the correction that match eToro. Run again it finds
nothing to convert (idempotent; a correction is a new deposit each time: give it once).

Refused: a portfolio not linked to an eToro USD account; a rate not > 0, or more than
MAX_RATE_GAP from the current mid (unless `force`); an empty reason; a correction ≤ 0; a
negative balance; orders of the portfolio still open at the broker; and, with `apply`,
no account snapshot or our cash after it beyond the broker's by more than the live
reconciliation's tolerance (that would trip its cash shortfall: reduce-only).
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
from smtrading.engine.quotesource import QuoteSource
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.portfolios.locks import lock_live_portfolio
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import clean_currency, deposit, get_cash_balances

ACCOUNT_CCY = "USD"
REASON_PREFIX = "conversione della cassa nella valuta del conto eToro: "
CORRECTION_PREFIX = "correzione della cassa come su eToro: "
MAX_RATE_GAP = Decimal("0.03")  # of the current mid


def _invalid(message: str, field: str, **details) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message,
                    {"field": field, **{k: str(v) for k, v in details.items()}})


def _positive(value: Decimal | None) -> bool:
    try:
        return value is not None and value.is_finite() and value > 0
    except (InvalidOperation, AttributeError):
        return False


async def _account_currency(link: BrokerLink) -> str | None:
    snap = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
    if snap.get("currency"):
        return str(snap["currency"]).upper()
    try:
        return adapter_class(link.kind).ACCOUNT_CURRENCY
    except SMTError:
        return None


def _broker_cash(link: BrokerLink) -> Decimal | None:
    snap = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
    try:
        cash = Decimal(str(snap.get("cash_available")))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return cash if cash.is_finite() else None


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
    session: AsyncSession, qs: QuoteSource, portfolio_id: UUID, *, currency: str,
    rate: Decimal, reason: str, apply: bool, author_id: str,
    correction: Decimal | None = None, force: bool = False,
) -> dict[str, Any]:
    """What the conversion does (or did, with `apply`): see the module docstring."""
    from smtrading.brokers.cash_movements import REBASE_PENDING, _our_cash, _watch
    from smtrading.brokers.live.reconcile import cash_tolerance
    from smtrading.brokers.sync import SETTLED_KINDS  # (circular imports)

    ccy = clean_currency(currency)
    if not _positive(rate):
        raise _invalid("il cambio deve essere un numero positivo", "rate")
    text = (reason or "").strip()
    if not text:
        raise _invalid("la motivazione è obbligatoria", "reason")
    if ccy == ACCOUNT_CCY:
        raise _invalid("la cassa è già nella valuta del conto", "currency")
    if correction is not None and not _positive(correction):
        raise _invalid("la correzione deve essere un importo positivo in USD", "correction")
    correction = quantize_money(correction, ACCOUNT_CCY) if correction else Decimal(0)
    try:  # before any lock: the provider may be asked
        mid: Decimal | None = await qs.get_fx_rate(ccy, ACCOUNT_CCY)
        eur_in_usd: Decimal | None = await qs.get_fx_rate("EUR", ACCOUNT_CCY)
    except SMTError:
        mid = eur_in_usd = None
    if not force and (mid is None or abs(rate - mid) > mid * MAX_RATE_GAP):
        raise _invalid(f"cambio {rate} lontano più del {MAX_RATE_GAP * 100:.0f}% dal cambio "
                       f"corrente ({mid if mid is not None else 'non disponibile'}): "
                       "controllalo, o --force", "rate", current=mid)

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

    # the whole link's cash in USD (as the cash-movement watch counts it) after the change
    broker = _broker_cash(link)
    ours_after = gap = tol = None
    try:
        ours, _ = await _our_cash(session, qs, link.id, ACCOUNT_CCY)
        ccy_now = amount * mid if mid is not None and amount else Decimal(0)
        ours_after = quantize_money(ours - ccy_now + usd + correction, ACCOUNT_CCY)
        if broker is not None:
            gap = broker - ours_after
        if eur_in_usd is not None:
            tol = cash_tolerance(abs(ours_after), eur_in_usd)
    except SMTError:
        pass
    after = dict(before)
    after[ccy] = Decimal(0)
    after[ACCOUNT_CCY] = after.get(ACCOUNT_CCY, Decimal(0)) + usd + correction
    snap_at = link.last_snapshot_at
    out: dict[str, Any] = {
        "applied": False, "portfolio": portfolio.name, "currency": ccy, "amount": amount,
        "usd": usd, "rate": rate, "current_rate": mid, "correction": correction,
        "before": before, "after": after, "broker_cash": broker,
        "broker_cash_read_at": snap_at.isoformat() if snap_at else None,
        "our_cash_after": ours_after, "gap_after": gap, "tolerance": tol,
        "journal_ids": [],
    }
    if amount == 0 and not correction:
        out.update(after=before, note=f"nessuna cassa in {ccy} da convertire")
        return out
    if not apply:
        out["note"] = "prova: nulla scritto (aggiungi --apply per scrivere)"
        return out
    if gap is None or tol is None:
        raise _invalid("cassa del broker o cambio non disponibili: impossibile controllare "
                       "il risultato; riprova dopo una lettura del conto", "correction")
    if -gap > tol:
        raise _invalid(f"dopo la correzione la nostra cassa ({ours_after} USD) supererebbe "
                       f"quella di eToro ({broker} USD) di {-gap}: la riconciliazione "
                       "metterebbe il portafoglio in sola riduzione", "correction",
                       gap=gap)

    async def acct(asset: str, kind: AccountKind, system: bool = False) -> UUID:
        return (await get_or_create_account(
            session, portfolio_id=None if system else portfolio.id, asset=asset,
            kind=kind)).id

    if amount > 0:
        fx = await post_journal(
            session, type=JournalType.FX, lines=[
                LineSpec(await acct(ccy, AccountKind.cash), amount.copy_negate()),
                LineSpec(await acct(ccy, AccountKind.system_fx, True), amount),
                LineSpec(await acct(ACCOUNT_CCY, AccountKind.system_fx, True),
                         usd.copy_negate()),
                LineSpec(await acct(ACCOUNT_CCY, AccountKind.cash), usd),
            ],
            author_type="admin", author_id=author_id,
            reason=f"{REASON_PREFIX}{text} (cambio {rate.normalize():f})"[:500])
        out["journal_ids"].append(fx.id)
    if correction:
        dep = await deposit(session, portfolio.id, correction, ACCOUNT_CCY,
                            author_id=author_id, reason=f"{CORRECTION_PREFIX}{text}"[:500])
        out["journal_ids"].append(dep.id)
    watch = await _watch(session, link.id)  # the next read: a silent new reference
    watch.baseline_gap = watch.pending_gap = None
    watch.last_outcome = REBASE_PENDING
    out.update(applied=True, after=await get_cash_balances(session, portfolio.id))
    return out
