"""Minor 1: the TV orders screen gets an option order's qty in contracts."""

import uuid
from decimal import Decimal

from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType, TimeInForce
from smtrading.tv.display import _order_contracts


def _order(symbol: str, qty: str) -> Order:
    return Order(id=uuid.uuid4(), portfolio_id=uuid.uuid4(), symbol=symbol, side=OrderSide.buy,
                 type=OrderType.limit, tif=TimeInForce.day, qty=Decimal(qty),
                 filled_qty=Decimal(0), status=OrderStatus.pending)


def test_option_order_in_contracts():
    assert _order_contracts(_order("AAPL270115C00200000", "300")) == {"contracts": 3}
    assert _order_contracts(_order("AAPL", "300")) == {}
