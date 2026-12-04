"""Alpaca live (real money). Built only on a LiveClient: every request goes through the
live gate. The URL is this class constant, never configuration.

Docs: https://docs.alpaca.markets/reference (orders, positions, account) and
https://docs.alpaca.markets/docs/fractional-trading (fractional/notional: day orders;
a gtc fractional order is sent as day and renewed, a gtc notional market order is sent
as day, alpaca_core).
"""

from typing import ClassVar

from smtrading.brokers.alpaca_core import _AlpacaProtocol
from smtrading.brokers.live import require_live_construction
from smtrading.brokers.registry import register
from smtrading.engine.models import Order, OrderType
from smtrading.instruments.models import AssetClass, Instrument


def _flag(value: object) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


@register
class AlpacaLiveAdapter(_AlpacaProtocol):
    """Config: `key_id`, `secret_key`, `crypto_enabled` (default false: live crypto is
    off until the account snapshot reports it active)."""

    kind: ClassVar[str] = "alpaca_live"
    live: ClassVar[bool] = True
    BASE_URL: ClassVar[str] = "https://api.alpaca.markets"

    def __init__(self, config: dict, http) -> None:
        require_live_construction(type(self), config, http)
        super().__init__(config, http)
        self.crypto_enabled = _flag(config.get("crypto_enabled", False))

    def supports(self, order: Order, instrument: Instrument) -> bool:
        if not super().supports(order, instrument):
            return False
        if instrument.asset_class is AssetClass.crypto:
            return self.crypto_enabled
        if order.notional is not None:  # notional: market orders only, sent as day
            # (alpaca_core._tif), whatever the tif asked: the portal's default is gtc
            # (04/12: a notional gtc buy on REA passed the preview, then was refused here)
            return order.type is OrderType.market
        # fractional shares (no trailing stop: the protocol): sent as day, a gtc resting
        # one renewed every session by BrokerSync (alpaca_core docstring)
        return True
