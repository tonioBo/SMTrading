"""The owner's maximum amount (12/12/2026 23:40), an additional limit on an agent's entry on a portfolio linked to a
real account: what a RIC-n / LAB-n strategy has open on ALL the real portfolios together, plus the new order, in EUR,
stays within the amount he wrote with his yes (`consensi_reali.importo_eur`).

The strategy is the RIC-n / LAB-n and every ref that is a copy of it (the parent adopting a candidate, a new STR-n):
they share the one amount. What a parent had open before adopting the candidate counts in full.
- Positions: the round trips still open (FIFO lots of the fills, `performance.strategies.fifo_trades`), given to a
  strategy by their opening order (`strategies.attribution`), at cost or at market, whichever is higher.
- Buys still open (waiting, queued, part filled): what is left of them, and the new order, as the live cash check
  values them (`risk.live_checks.remaining_buy_value`).

Refused, never guessed: no price, no exchange rate, a price not confirmed (stale); an agent's position or buy without
its strategy, or a position the fills do not explain, in the strategy's symbols. The owner's own orders (portal) and
the automatic rules' are not the strategy's.

Two entries at once, also on two portfolios: the request's row is locked until the end of the transaction (after the
portfolio's lock, as everywhere), so the second sees the first's order. The caller is the engine, after the yes/no
gates (`ricerca.regole`, `lab.rules`)."""

from collections import defaultdict
from collections.abc import Awaitable, Callable
from decimal import Decimal, localcontext
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi import service as consensi
from smtrading.consensi.copie import definizione
from smtrading.engine.models import OPEN_STATUSES, Order, OrderSide
from smtrading.engine.quotesource import QuoteSource
from smtrading.instruments.models import Instrument
from smtrading.portfolios.models import Portfolio

_PREC = 60
EUR = "EUR"
NON_DELLA_STRATEGIA = frozenset({"admin", "system"})  # the orders' sources that are never a strategy's of the agents
RESIDUO = Decimal("0.001")  # ledger against fills: the rounding of a broker's fractions


def euro(v: Decimal) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " €"


async def originali(session: AsyncSession, ref: str) -> list[str]:
    """The RIC-n / LAB-n whose amount binds `ref`: itself, or the admitted ones it is a copy of."""
    if consensi.RIC.fullmatch(ref) or consensi.LAB.fullmatch(ref):
        return [ref]
    from smtrading.ricerca.regole import corrispondenti
    d = await definizione(session, ref)
    if d is None:
        return []
    found = {c.ref for c in await corrispondenti(session, d)} | {n for n in d.nomi if consensi.LAB.fullmatch(n)}
    return [r for r in sorted(found) if await consensi.ammessa(session, r)]


def _ignoto(ref: str, why: str) -> SMTError:
    return SMTError(ErrorCode.FORBIDDEN, f"{ref}: non si può sapere quanto è già impegnato sui conti reali ({why}). "
                    "Ordine rifiutato per sicurezza", {"strategy": ref, "reason": "importo_conti_reali_ignoto"})


async def _eur(qs: QuoteSource, amount: Decimal, ccy: str) -> Decimal:
    if amount == 0 or ccy == EUR:
        return amount
    with localcontext() as ctx:
        ctx.prec = _PREC
        return amount * await qs.get_fx_rate(ccy, EUR)


async def _simboli(session: AsyncSession, ref: str) -> set[str]:
    """The symbols the strategy trades."""
    from smtrading.lab.models import LabStrategy
    from smtrading.ricerca.models import RicercaCandidata
    if consensi.RIC.fullmatch(ref):
        return set(await session.scalar(select(RicercaCandidata.simboli).where(RicercaCandidata.ref == ref)) or [])
    decl = await session.scalar(select(LabStrategy.declaration).where(LabStrategy.ref == ref)) or {}
    return set(decl.get("universe") or [])


async def _conti_reali(session: AsyncSession) -> list[UUID]:
    from smtrading.brokers.models import BrokerLink
    from smtrading.brokers.service import LIVE_KINDS
    return list(await session.scalars(select(Portfolio.id).join(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
                                      .where(BrokerLink.kind.in_(LIVE_KINDS)).order_by(Portfolio.id)))


async def impegnato(session: AsyncSession, qs: QuoteSource, ref: str, simboli: set[str], *,
                    escluso: UUID | None = None, redis=None) -> Decimal:
    """EUR open on the real portfolios for `ref` (a RIC-n / LAB-n) and its copies; `escluso`: an order being changed."""
    from smtrading.ledger.models import Account, AccountBalance, AccountKind
    from smtrading.performance.strategies import _fills, fifo_trades, settle_option_trades
    from smtrading.risk.live_checks import remaining_buy_value
    from smtrading.strategies.attribution import order_attributor
    from smtrading.valuation.service import value_portfolio

    pids = await _conti_reali(session)
    held = {(pid, sym): qty for pid, sym, qty in (await session.execute(
        select(Account.portfolio_id, Account.asset, AccountBalance.balance)
        .join(AccountBalance, AccountBalance.account_id == Account.id)
        .where(Account.portfolio_id.in_(pids), Account.kind == AccountKind.position,
               AccountBalance.balance != 0))).all()}
    fills, _, orders = await _fills(session, pids)
    trades = fifo_trades(fills)
    await settle_option_trades(session, trades)
    trades = [t for t in trades if t.open_qty and (t.portfolio_id, t.symbol) in held]
    buys = [o for o in await session.scalars(select(Order).where(
        Order.portfolio_id.in_(pids), Order.side == OrderSide.buy, Order.status.in_(OPEN_STATUSES),
        Order.reduce_only.is_not(True)).execution_options(populate_existing=True)) if o.id != escluso]
    attribute = await order_attributor(session, [orders[t.order_id] for t in trades] + buys)
    mine: Callable[[Order], Awaitable[bool]] = _di(session, ref, simboli, attribute)

    total = Decimal(0)
    explained: dict[tuple, Decimal] = defaultdict(Decimal)
    strategy: list = []
    for t in trades:
        explained[(t.portfolio_id, t.symbol)] += t.open_qty if t.direction == "long" else -t.open_qty
        if await mine(orders[t.order_id]):
            strategy.append(t)
    touched = {(t.portfolio_id, t.symbol) for t in strategy}
    for key, qty in held.items():
        if (key[1] in simboli or key in touched) and abs(qty) > abs(explained[key]) * (1 + RESIDUO):
            raise _ignoto(ref, f"la posizione in {key[1]} non corrisponde agli eseguiti")
    marks = {}
    for pid in sorted({pid for pid, _ in touched}, key=str):
        v = await value_portfolio(session, qs, pid, redis=redis)
        marks |= {(pid, p.symbol): None if p.stale else p.mark for p in v.positions}
    for t in strategy:
        mark = marks.get((t.portfolio_id, t.symbol))
        if mark is None:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "quote unavailable", {"symbol": t.symbol})
        with localcontext() as ctx:
            ctx.prec = _PREC
            value = max(t.open_value, t.open_qty * mark)
        total += await _eur(qs, value, t.currency)
    for o in buys:
        if await mine(o):
            instrument = await session.get_one(Instrument, o.symbol)
            total += await _eur(qs, await remaining_buy_value(qs, instrument, o), instrument.currency)
    return total


def _di(session: AsyncSession, ref: str, simboli: set[str], attribute) -> Callable[[Order], Awaitable[bool]]:
    """Whether an order is of `ref` or of a copy of it; refuses when that cannot be known."""
    known: dict[str, bool] = {ref: True}

    async def mine(o: Order) -> bool:
        r = await attribute(o)
        if r is None:
            if o.symbol in simboli and o.source not in NON_DELLA_STRATEGIA:
                raise _ignoto(ref, f"un acquisto di {o.symbol} è senza strategia")
            return False
        if r not in known:
            known[r] = ref in await originali(session, r)
        return known[r]
    return mine


async def controlla(session: AsyncSession, qs: QuoteSource, *, portfolio: Portfolio, instrument: Instrument,
                    client_order_id: str | None, ordine: Order, escluso: UUID | None = None, redis=None) -> None:
    """Refuse `ordine` (the new buy, not stored; or the changed one, with `escluso` its id) over the amount."""
    from smtrading.lab.rules import _real
    from smtrading.risk.live_checks import remaining_buy_value
    from smtrading.strategies.attribution import strategy_of_client_order_id
    if not await _real(session, portfolio):
        return
    ref = await strategy_of_client_order_id(session, portfolio.id, client_order_id)
    if ref is None:
        return
    for o in await originali(session, ref):
        st = await consensi.stato(session, o, lock=True)
        if not st.ammessa:  # taken back while this order waited for the lock
            raise SMTError(ErrorCode.FORBIDDEN, f"{o}: sui conti reali solo col sì di Matteo nel portale",
                           {"strategy": ref})
        try:
            nuovo = await _eur(qs, await remaining_buy_value(qs, instrument, ordine), instrument.currency)
            gia = await impegnato(session, qs, o, await _simboli(session, o) | {instrument.symbol},
                                  escluso=escluso, redis=redis)
        except SMTError as e:
            if e.code == ErrorCode.FORBIDDEN:
                raise
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                           f"{o}: manca un prezzo o un cambio aggiornato per calcolare quanto è impegnato sui conti "
                           "reali. Ordine rifiutato per sicurezza, riprova più tardi",
                           {"strategy": ref, **(e.details or {})}) from e
        tetto = st.riga.importo_eur
        if gia + nuovo > tetto:
            raise SMTError(ErrorCode.RISK_LIMIT_EXCEEDED,
                           f"{o}: oltre l'importo massimo deciso da Matteo per questa strategia sui conti reali. Già "
                           f"impegnati {euro(gia)}, con questo ordine {euro(gia + nuovo)}, massimo {euro(tetto)}",
                           {"strategy": ref, "originale": o, "reason": "importo_conti_reali", "massimo_eur": str(tetto),
                            "impegnato_eur": f"{gia:.2f}", "ordine_eur": f"{nuovo:.2f}"})
