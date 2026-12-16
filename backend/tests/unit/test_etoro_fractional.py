"""Fractional quantities of European instruments on eToro (RIT, 15/12/2026).

eToro declares `unitsQuantityType: fractional` for the EU instruments of the real
account, while the catalog keeps a lot of 1 for every eu_equity (Laboratorio, research
and backtests use it). The pieces, without database or network:

- the position lot (`position_lot`): what a position of the class can be in, the finest
  fraction a broker trades (eToro: 0.01 units, conservative: the API docs give no step);
- the eToro adapter: `fractional_lot` and `exact_position_step` of an EU instrument;
- the eligibility's `minPositionExposure` read into the tradability answer (USD).
"""

import json
from decimal import Decimal

import httpx
import pytest

from smtrading.brokers.alpaca_paper import AlpacaPaperAdapter
from smtrading.brokers.etoro_demo import EtoroDemoAdapter
from smtrading.brokers.live.etoro_live import EtoroLiveAdapter
from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.t212_demo import T212DemoAdapter
from smtrading.brokers.tradable import Tradability, buyable
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.instruments.service import (
    FRACTION_STEP,
    exact_held,
    floor_to_lot,
    position_lot,
    whole_sell,
)

D = Decimal
ONE = D(1)
KEYS = {"api_key": "CANARYAPIKEY0001", "user_key": "CANARYUSERKEY-0002"}


def _inst(symbol="ENEL.MI", ac=AssetClass.eu_equity, cur="EUR", lot=ONE):
    return Instrument(symbol=symbol, name=symbol, asset_class=ac, market="X", currency=cur,
                      provider_symbols={}, lot_size=lot)


def test_position_lot_is_the_finest_fraction_of_the_class():
    assert FRACTION_STEP[AssetClass.eu_equity] == D("0.01")
    assert position_lot(D(1), AssetClass.eu_equity) == D("0.01")
    assert position_lot(D("0.000001"), AssetClass.us_equity) == D("0.000001")
    assert position_lot(D("0.00000001"), AssetClass.crypto) == D("0.00000001")
    assert position_lot(D(1), AssetClass.forex) == D(1)
    assert position_lot(D(100), AssetClass.us_option) == D(100)
    assert position_lot(None, AssetClass.eu_equity) is None
    # a whole position stays whole when floored to it (Laboratorio holds whole units)
    assert floor_to_lot(D(3), position_lot(D(1), AssetClass.eu_equity)) == D(3)


def test_a_fractional_position_sells_in_part_or_whole():
    lot = step = D("0.01")
    assert whole_sell(D(2), D("2.43"), lot, step) == D(2)  # 0.43 left: a position
    assert whole_sell(D("2.425"), D("2.43"), lot, step) == D("2.43")  # less than a lot
    assert exact_held(D("2.43"), lot, step) == D("2.43")
    # with the catalog lot the same sell would take all of it (the old behaviour)
    assert whole_sell(D(2), D("2.43"), D(1), step) == D("2.43")


@pytest.mark.parametrize("cls", [EtoroLiveAdapter, EtoroDemoAdapter])
def test_etoro_trades_eu_instruments_in_hundredths(cls):
    assert cls.fractional_lot(_inst()) == D("0.01")
    # a sale of all of a position is exact even finer than hundredths (16/12)
    assert cls.exact_position_step(_inst()) == D("1e-10")
    us = _inst("AAPL", AssetClass.us_equity, "USD", D("0.000001"))
    assert cls.fractional_lot(us) is None  # already finer in the catalog
    assert cls.fractional_lot(_inst("BTC-USD", AssetClass.crypto, "USD", D("0.00000001"))) \
        is None


@pytest.mark.parametrize("cls", [AlpacaPaperAdapter, T212DemoAdapter])
def test_other_brokers_keep_the_catalog_lot(cls):
    assert cls.fractional_lot(_inst()) is None


def test_the_minimum_exposure_travels_with_the_answer_and_never_changes_equality():
    t = buyable(fractional=True, partial_close=True, min_exposure_usd="10.0")
    assert t == Tradability(True, True, False, True, True, None)  # not part of equality
    back = Tradability.loads(json.dumps({**json.loads(t.dumps()), "at": 1}))
    assert back is not None and back.min_exposure_usd == "10.0"
    assert t.dto()["min_order_usd"] == "10.0"
    assert Tradability.loads(json.dumps({"tradable": True})).min_exposure_usd is None


async def test_etoro_reads_fractional_and_the_minimum_exposure():
    fake = FakeLiveBroker(price=D(10))
    async with httpx.AsyncClient(transport=fake.transport()) as http:
        got = await EtoroDemoAdapter(dict(KEYS), http).tradability([_inst()])
    assert got["ENEL.MI"].fractional is True
    assert got["ENEL.MI"].min_exposure_usd == "10"
