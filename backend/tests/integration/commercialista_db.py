"""Un conto reale inventato nel database, per le prove del fascicolo."""

import hashlib
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal as D

from general_view import link_real_money

from smtrading.brokers.live.models import CashMovement
from smtrading.brokers.models import BrokerLink, Reconciliation
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import AccountKind, Journal, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.models import Bar1d


async def strumento(s, symbol, nome, valuta="USD", settore="Industria"):
    if await s.get(Instrument, symbol) is None:
        s.add(Instrument(symbol=symbol, name=nome, market="X", currency=valuta, sector=settore,
                         asset_class=AssetClass.us_equity if valuta == "USD" else AssetClass.eu_equity))
        await s.flush()


async def eseguito(s, pid, symbol, lato, q, p, quando, fee="0", source="broker", link_id=None):
    """Su un conto vero, salvo `source="sim"`; senza `link_id` è quello del portafoglio."""
    if link_id is None and source == "broker":
        link_id = (await s.get(Portfolio, pid)).broker_link_id
    o = Order(broker_link_id=link_id, portfolio_id=pid, symbol=symbol, side=OrderSide(lato), type=OrderType.market, qty=D(q),
              status=OrderStatus.filled, source="agent")
    h = hashlib.sha256(uuid.uuid4().bytes).hexdigest()
    j = Journal(type=JournalType.TRADE, author_type="system", prev_hash=h, hash=hashlib.sha256(h.encode()).hexdigest())
    s.add_all([o, j])
    await s.flush()
    f = Fill(order_id=o.id, portfolio_id=pid, symbol=symbol, side=OrderSide(lato), qty=D(q), price=D(p), fee_amount=D(fee),
             fee_currency="USD", journal_id=j.id, created_at=quando, source=source)
    s.add(f)
    await s.flush()
    return f


async def registra(s, pid, tipo, importo, motivo, fill_id=None, asset="USD"):
    cassa = await get_or_create_account(s, portfolio_id=pid, asset=asset, kind=AccountKind.cash)
    altro = await get_or_create_account(s, portfolio_id=None, asset=asset, kind=AccountKind.system_equity)
    return await post_journal(s, type=tipo, lines=[LineSpec(cassa.id, D(importo)), LineSpec(altro.id, -D(importo))],
                              author_type="admin", author_id="prova", reason=motivo, fill_id=fill_id)


async def conto_alpaca(s, nome="Alpaca Prova real"):
    """Comprate 2 AAA a 10 il 3 marzo, venduta 1 a 20 il 4; versati 1000; cassa 999,98 (due centesimi di commissioni)."""
    await strumento(s, "FINTA", "Azienda Finta Inc.")
    p = Portfolio(name=f"C-{uuid.uuid4().hex[:8]}")
    s.add(p)
    await s.flush()
    await link_real_money(s, p.id, name=nome)
    link = await s.get(BrokerLink, p.broker_link_id)
    link.last_account_snapshot = {"currency": "USD", "cash_available": "999.98", "reconciled_at": "2026-04-01T12:00:00+00:00"}
    link.last_snapshot_at = datetime(2026, 4, 1, 12, tzinfo=UTC)
    # le 2 di notte UTC del 5 marzo sono ancora il 4 a New York
    await eseguito(s, p.id, "FINTA", "buy", 2, 10, datetime(2026, 3, 3, 15, tzinfo=UTC))
    await eseguito(s, p.id, "FINTA", "sell", 1, 20, datetime(2026, 3, 5, 2, tzinfo=UTC))
    s.add_all([
        CashMovement(link_id=link.id, broker_id="1", kind="CSD", category="versamento", day=date(2026, 3, 1), amount=D(1000),
                     currency="USD", status="ignorato"),
        Position(portfolio_id=p.id, symbol="FINTA", qty=D(1)),
        Reconciliation(broker_link_id=link.id, portfolio_id=p.id, ts=datetime(2026, 4, 1, 12, tzinfo=UTC), diffs=[], ok=True),
        Bar1d(symbol="FINTA", day=date(2026, 3, 30), ts=datetime(2026, 3, 30, tzinfo=UTC), open=D(1), high=D(1), low=D(1),
              close=D(25), provider="prova")])
    await registra(s, p.id, JournalType.DEPOSIT, 1000, "initial deposit")
    for tipo in ("REG", "CAT"):
        await registra(s, p.id, JournalType.FEE, "-0.01", f"commissione del broker {tipo} 2026-03-04: finta [x]")
    return p, link
