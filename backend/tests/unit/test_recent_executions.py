"""«Ultimi eseguiti»: the realized result of an order on the average cost, replaying the
fills of a portfolio+symbol through the position projection (`replay_results`)."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from smtrading.engine.models import OrderSide
from smtrading.performance.executions import replay_results
from smtrading.performance.strategies import FillIn

D = Decimal
T0 = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
PID = uuid.uuid4()


def fill(side: str, qty, price, minutes: int, order_id=None) -> FillIn:
    return FillIn(order_id=order_id or uuid.uuid4(), client_order_id=None, portfolio_id=PID,
                  symbol="AAPL", currency="USD", side=OrderSide(side), qty=D(qty),
                  price=D(price), ts=T0 + timedelta(minutes=minutes), costs={})


def test_gain_on_the_average_cost():
    buys = [fill("buy", 10, 100, 0), fill("buy", 10, 120, 1)]  # average 110
    sell = fill("sell", 20, 121, 2)
    r = replay_results([*buys, sell], [], [])
    assert not r[buys[0].order_id].reduces
    res = r[sell.order_id]
    assert res.reduces and res.known
    assert res.pnl == D(220) and res.basis == D(2200)  # +10 % on 2200


def test_loss():
    buy, sell = fill("buy", 5, 200, 0), fill("sell", 5, 150, 1)
    res = replay_results([buy, sell], [], [])[sell.order_id]
    assert res.known and res.pnl == D(-250) and res.basis == D(1000)


def test_partial_sell_keeps_the_average_for_the_rest():
    buy = fill("buy", 10, 100, 0)
    s1, s2 = fill("sell", 4, 110, 1), fill("sell", 6, 90, 2)
    r = replay_results([buy, s1, s2], [], [])
    assert r[s1.order_id].pnl == D(40) and r[s1.order_id].basis == D(400)
    assert r[s2.order_id].pnl == D(-60) and r[s2.order_id].basis == D(600)


def test_one_order_in_several_fills_sums_them():
    oid = uuid.uuid4()
    buy = fill("buy", 10, 100, 0)
    a, b = fill("sell", 3, 110, 1, oid), fill("sell", 7, 120, 2, oid)
    res = replay_results([buy, a, b], [], [])[oid]
    assert res.known and res.pnl == D(170) and res.basis == D(1000)


def test_unknown_when_the_fills_do_not_explain_the_sell():
    """Shares held before the link (no fill of their purchase): no basis."""
    sell = fill("sell", 5, 150, 0)
    res = replay_results([sell], [], [])[sell.order_id]
    assert res.reduces and not res.known
    buy, oversell = fill("buy", 2, 100, 1), fill("sell", 5, 150, 2)
    res = replay_results([buy, oversell], [], [])[oversell.order_id]
    assert not res.known


def test_a_split_while_open_makes_it_unknown_until_flat():
    buy, sell = fill("buy", 10, 100, 0), fill("sell", 10, 60, 5)
    split = [T0 + timedelta(minutes=2)]
    assert not replay_results([buy, sell], split, [])[sell.order_id].known
    later_buy, later_sell = fill("buy", 1, 50, 10), fill("sell", 1, 55, 11)
    r = replay_results([buy, sell, later_buy, later_sell], split, [])
    assert r[later_sell.order_id].known and r[later_sell.order_id].pnl == D(5)
    # a split while flat changes nothing
    r = replay_results([later_buy, later_sell], [T0], [])
    assert r[later_sell.order_id].known


def test_an_option_event_flattens_the_position():
    buy = fill("buy", 100, 2, 0)
    after = fill("sell", 100, 3, 10)  # the expired contracts are gone: no basis
    res = replay_results([buy, after], [], [T0 + timedelta(minutes=5)])[after.order_id]
    assert not res.known


def test_a_buy_covering_a_short_has_its_result():
    short, cover = fill("sell", 10, 100, 0), fill("buy", 10, 90, 1)
    r = replay_results([short, cover], [], [])
    assert not r[short.order_id].known  # a sell without a long: no basis
    res = r[cover.order_id]
    assert res.reduces and res.known and res.pnl == D(100) and res.basis == D(1000)
