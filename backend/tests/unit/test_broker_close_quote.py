"""K2 (Matteo 15/12), restricted after the revisione 16/12 (R1): the quote exemption (no
age check, last known price for a suspect or missing quote) is only for the reduce-only
market orders of «Chiudi tutte le posizioni reali» and close_position on a broker-linked
portfolio, stocks and ETFs: never an option (a sell_to_close at market stays as before),
never an agent's other reduce-only market order."""

import pytest

from smtrading.engine.models import OrderType
from smtrading.instruments.models import AssetClass
from smtrading.risk.checks import broker_close

BASE = {"order_type": OrderType.market, "reduce_only": True, "linked": True,
        "asset_class": AssetClass.us_equity, "close_request": True}


def test_a_close_of_a_stock_on_a_broker_is_exempt():
    assert broker_close(**BASE)


@pytest.mark.parametrize("asset_class", [AssetClass.us_equity, AssetClass.eu_equity])
def test_stocks_and_etfs_are_exempt(asset_class):
    assert broker_close(**{**BASE, "asset_class": asset_class})


@pytest.mark.parametrize("change", [
    {"asset_class": AssetClass.us_option},  # sell_to_close at market: as before
    {"asset_class": AssetClass.crypto},  # stocks and ETFs only (the decision)
    {"close_request": False},  # not flatten / close_position
    {"order_type": OrderType.limit},
    {"reduce_only": False},
    {"linked": False},
])
def test_anything_else_is_not_exempt(change):
    assert not broker_close(**{**BASE, **change})
