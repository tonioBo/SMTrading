"""«Ultimi eseguiti» (dashboard, Matteo 10/12): the last filled orders of the general
views' portfolios (`general_portfolio_ids`, today the real-money ones) and, mixed in by
time, their orders rejected in the last REJECTED_DAYS days. Canceled, expired, accepted
and still open orders are left out. Newest first, at most `limit` rows in all.

One row per order: a filled order's time is its last fill's, its qty and price the
order's filled qty and average fill price, its value qty × price (instrument currency).
A rejected order's time is its last update (the rejection), with its code and message.

The realized result of an order that reduces a position (every sell, a buy covering a
short) is the one of the position projection (`positions.service.apply_fill`, the
«prezzo medio» of the Posizioni page): (fill price − average cost before the fill) ×
closed qty, summed over the order's fills, replaying every fill of the portfolio+symbol
in time order. Gross: the fees and FX costs are not in it (they are not in the
projection either). `realized_pnl_pct` = result / (average cost × closed qty) × 100;
`realized_pnl_eur` at the current FX rate (like «Diario operazioni»), None without a
rate. None («—», «risultato non calcolabile») when the cost basis is unknown: the fill
sells more than the replayed position holds (shares the fills do not explain, e.g. held
before the account was linked), or a split moved the position while it was open (the
replay no longer matches until the position goes flat). An option's expiry, exercise or
settlement (an `option_events` row) flattens the replayed position, as it does the
projection.

`trade_key` is the «Diario operazioni» trade of the order (the FIFO trade it opened or
the first one it closed, `performance.journal`), the order's detail page
(`/diario-operazioni/<key>`); None for a rejected order.
"""

import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus
from smtrading.engine.quotesource import QuoteSource
from smtrading.instruments.models import Instrument
from smtrading.ledger.models import Account, AccountKind, Journal, JournalLine, JournalType
from smtrading.performance.journal import _keys
from smtrading.performance.strategies import _PREC, FillIn, _fills, _Rates, fifo_trades
from smtrading.portfolios.models import (
    Portfolio,
    general_portfolio_ids,
    real_money_portfolio_ids,
)
from smtrading.positions.service import PositionState, apply_fill

DEFAULT_LIMIT = 15
MAX_LIMIT = 15
REJECTED_DAYS = 7
_PCT_Q = Decimal("0.01")
_MONEY_Q = Decimal("0.01")


class _Result:
    """The realized result of one order, summed over its reducing fills."""

    def __init__(self) -> None:
        self.reduces = False
        self.known = True
        self.pnl = Decimal(0)
        self.basis = Decimal(0)  # average cost × closed qty


def replay_results(fills: list[FillIn], taints: list[datetime], flats: list[datetime]
                   ) -> dict[uuid.UUID, _Result]:
    """order id → its realized result, replaying the fills of ONE portfolio+symbol (time
    order) through the position projection. `taints`: splits (the replay is unsure from
    there while the position is open); `flats`: option events (the position closes)."""
    state = PositionState(Decimal(0), Decimal(0), Decimal(0))
    tainted = False
    out: dict[uuid.UUID, _Result] = {}
    marks = sorted([(t, "taint") for t in taints] + [(t, "flat") for t in flats])
    i = 0
    with localcontext() as ctx:
        ctx.prec = _PREC
        for f in sorted(fills, key=lambda f: f.ts):
            while i < len(marks) and marks[i][0] <= f.ts:
                if marks[i][1] == "flat":
                    state, tainted = PositionState(Decimal(0), Decimal(0), state.realized_pnl), False
                elif state.qty != 0:
                    tainted = True
                i += 1
            old = state.qty
            delta = f.qty if f.side == OrderSide.buy else -f.qty
            reduces = old != 0 and (old > 0) != (delta > 0)
            r = out.setdefault(f.order_id, _Result())
            if f.side == OrderSide.sell or reduces:
                r.reduces = True
                if not reduces or f.qty > abs(old) or tainted:
                    r.known = False  # the fills do not explain what is sold
                else:
                    r.pnl += (f.price - state.avg_price) * f.qty * (1 if old > 0 else -1)
                    r.basis += state.avg_price * f.qty
            state = apply_fill(state, f.side, f.qty, f.price)
            if state.qty == 0:
                tainted = False
    return out


def _trade_keys(fills: list[FillIn]) -> dict[uuid.UUID, str]:
    """order id → the key of the FIFO trade it opened or the first one it closed."""
    trades = fifo_trades(fills)
    keys = _keys(trades)
    out: dict[uuid.UUID, str] = {}
    for t in sorted(trades, key=lambda t: t.opened_at):
        for f, _, _ in t.legs:
            out.setdefault(f.order_id, keys[id(t)])
    return out


def _s(v: Decimal | None) -> str | None:
    return None if v is None else str(v)


async def recent_executions(session: AsyncSession, qs: QuoteSource, *, now: datetime,
                            limit: int = DEFAULT_LIMIT) -> list[dict[str, Any]]:
    shown = general_portfolio_ids()
    last_fill = (select(Fill.order_id, func.max(Fill.created_at).label("ts"))
                 .group_by(Fill.order_id).subquery())
    filled = (await session.execute(
        select(Order, last_fill.c.ts)
        .join(last_fill, last_fill.c.order_id == Order.id)
        .where(Order.status == OrderStatus.filled, Order.portfolio_id.in_(shown))
        .order_by(last_fill.c.ts.desc(), Order.id.desc()).limit(limit)
    )).all()
    rejected = (await session.execute(
        select(Order, Order.updated_at)
        .where(Order.status == OrderStatus.rejected, Order.portfolio_id.in_(shown),
               Order.updated_at >= now - timedelta(days=REJECTED_DAYS))
        .order_by(Order.updated_at.desc(), Order.id.desc()).limit(limit)
    )).all()
    rows = sorted([(o, ts) for o, ts in filled] + [(o, ts) for o, ts in rejected],
                  key=lambda r: (r[1], str(r[0].id)), reverse=True)[:limit]
    if not rows:
        return []
    pids = {o.portfolio_id for o, _ in rows}
    names = dict((await session.execute(
        select(Portfolio.id, Portfolio.name).where(Portfolio.id.in_(pids)))).all())
    real = set(await session.scalars(real_money_portfolio_ids()))
    symbols = {o.symbol for o, _ in rows}
    ccys = dict((await session.execute(
        select(Instrument.symbol, Instrument.currency).where(Instrument.symbol.in_(symbols))
    )).all())

    pairs = {(o.portfolio_id, o.symbol) for o, _ in rows if o.status == OrderStatus.filled}
    results: dict[uuid.UUID, _Result] = {}
    keys: dict[uuid.UUID, str] = {}
    if pairs:
        taints: dict[tuple, list[datetime]] = defaultdict(list)
        for pid, sym, ts in (await session.execute(
            select(Account.portfolio_id, Account.asset, Journal.created_at)
            .join(JournalLine, JournalLine.account_id == Account.id)
            .join(Journal, Journal.id == JournalLine.journal_id)
            .where(Journal.type == JournalType.CORPORATE_ACTION,
                   Account.kind == AccountKind.position,
                   Account.portfolio_id.in_({p for p, _ in pairs}),
                   Account.asset.in_({s for _, s in pairs}))
        )).all():
            taints[(pid, sym)].append(ts)
        from smtrading.options.models import OptionEvent

        flats: dict[tuple, list[datetime]] = defaultdict(list)
        for pid, sym, at in (await session.execute(
            select(OptionEvent.portfolio_id, OptionEvent.symbol, OptionEvent.at)
            .where(OptionEvent.portfolio_id.in_({p for p, _ in pairs}),
                   OptionEvent.symbol.in_({s for _, s in pairs}),
                   OptionEvent.kind.in_(("expire", "exercise", "cash_settle")))
        )).all():
            flats[(pid, sym)].append(at)
        for pid, sym in sorted(pairs, key=lambda p: (str(p[0]), p[1])):
            fills, _, _ = await _fills(session, [pid], portfolio_id=pid, symbol=sym)
            results.update(replay_results(fills, taints[(pid, sym)], flats[(pid, sym)]))
            keys.update(_trade_keys(fills))

    rates = _Rates(qs)
    out = []
    for o, ts in rows:
        ccy = ccys.get(o.symbol, "EUR")
        item: dict[str, Any] = {
            "kind": "filled" if o.status == OrderStatus.filled else "rejected",
            "order_id": str(o.id), "portfolio_id": str(o.portfolio_id),
            "portfolio_name": names.get(o.portfolio_id), "real": o.portfolio_id in real,
            "ts": ts.isoformat(), "side": o.side.value, "symbol": o.symbol, "currency": ccy,
            "qty": None, "price": None, "value": None, "notional": _s(o.notional),
            "closes": False, "realized_pnl": None, "realized_pnl_eur": None,
            "realized_pnl_pct": None, "trade_key": None,
            "reject_code": None, "reject_message": None,
        }
        if o.status == OrderStatus.rejected:
            item.update(qty=_s(o.qty), price=_s(o.limit_price or o.stop_price),
                        reject_code=o.reject_code, reject_message=o.reject_message)
            out.append(item)
            continue
        qty, price = o.filled_qty, o.avg_fill_price
        with localcontext() as ctx:
            ctx.prec = _PREC
            value = qty * price if price is not None else None
        item.update(qty=_s(qty), price=_s(price),
                    value=_s(None if value is None else value.quantize(_MONEY_Q)),
                    trade_key=keys.get(o.id))
        r = results.get(o.id)
        if r is not None and r.reduces:
            item["closes"] = True
            if r.known and r.basis > 0:
                with localcontext() as ctx:
                    ctx.prec = _PREC
                    eur = await rates.eur(r.pnl, ccy)
                    pct = r.pnl / r.basis * 100
                item.update(
                    realized_pnl=str(r.pnl.quantize(_MONEY_Q)),
                    realized_pnl_eur=_s(None if eur is None else eur.quantize(_MONEY_Q)),
                    realized_pnl_pct=str(pct.quantize(_PCT_Q)))
        out.append(item)
    return out
