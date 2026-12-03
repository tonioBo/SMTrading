"""The rule cost check (never blocking) and get_decision_costs' totals: the pure parts."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from smtrading.autorules.cost_check import DEFAULT_SPREAD_PCT, cost_check, quote_spread, spread_pct
from smtrading.common.errors import SMTError
from smtrading.instruments.models import AssetClass
from smtrading.marketdata.types import Quote
from smtrading.mcp.tools_decision_costs import totals
from smtrading.mcp.tools_target_cost import _family, _pct

D = Decimal
NOW = datetime(2026, 12, 2, tzinfo=UTC)


def _q(bid, ask, suspect=None):
    return Quote("X", None if bid is None else D(bid), None if ask is None else D(ask), D(100), NOW, "test", suspect)


def test_alpaca_crypto_default_target_cannot_win():
    # Alpaca crypto 0.25 % per side + 0.10 % default spread: a +0.5 % target is below the round trip itself
    out = cost_check(D("0.5"), D("0.10"), "default", D("0.5"), D("0.3"))
    assert out["round_trip_cost_pct"] == "0.6000" and out["below_3x_costs"] is True
    assert out["target_over_cost"] == "0.83" and out["stop_over_cost"] == "0.50" and out["multiple"] == "3"


def test_wide_enough_target():
    out = cost_check(D(0), D("0.02"), "quote", D("0.5"), D("0.3"))
    assert out["below_3x_costs"] is False and out["target_over_cost"] == "25.00" and out["spread_source"] == "quote"


def test_zero_cost_has_no_ratio():
    out = cost_check(D(0), D(0), "quote", D("0.5"), None)
    assert out["target_over_cost"] is None and out["stop_over_cost"] is None and out["below_3x_costs"] is False


def test_spread_from_quote():
    pct, source = spread_pct(_q("99.95", "100.05"), AssetClass.us_equity)
    assert source == "quote" and pct.quantize(D("0.0001")) == D("0.1000")


@pytest.mark.parametrize("quote", [None, _q(None, "100"), _q("100", None), _q("101", "100"), _q("0", "1"),
                                   _q("99", "100", suspect="jump"),
                                   _q("232.9", "249.6")])  # 03/12: AAPL ~7 % on the free feed off-hours
def test_default_spread_without_a_usable_quote(quote):
    assert spread_pct(quote, AssetClass.crypto) == (DEFAULT_SPREAD_PCT[AssetClass.crypto], "default")


async def test_quote_spread_survives_a_failing_source():
    class Broken:
        async def get_quotes(self, symbols):
            raise RuntimeError("down")

    assert await quote_spread(Broken(), "X", AssetClass.eu_equity) == (DEFAULT_SPREAD_PCT[AssetClass.eu_equity],
                                                                         "default")


@pytest.mark.parametrize(("broker", "family"), [("alpaca", "alpaca"), ("Alpaca", "alpaca"), ("alpaca_live", "alpaca"),
                                                ("etoro_demo", "etoro"), ("t212", "t212"), ("Trading212", "t212")])
def test_broker_family(broker, family):
    assert _family(broker) == family


@pytest.mark.parametrize("broker", ["ibkr", "", None, 3])
def test_unknown_broker(broker):
    with pytest.raises(SMTError):
        _family(broker)


@pytest.mark.parametrize("v", [0, -1, "51", "abc", "nan"])
def test_bad_pct(v):
    with pytest.raises(SMTError):
        _pct(v, "target_pct", required=True)


def test_pct_required():
    with pytest.raises(SMTError):
        _pct(None, "stop_pct", required=True)
    assert _pct("0.50", "target_pct", required=True) == D("0.5")


def test_totals():
    t = totals(D("511"), D("26"), D("0.9"), 9)
    assert t["cost_eur"] == D("459.90") and t["result_after_cost_eur"] == D("-433.90")
    assert t["cost_usd_per_eur_result"] == D("19.65") and t["yearly_cost_usd_at_pace"] == D("20723.89")


def test_totals_without_rate_result_or_days():
    t = totals(D("10"), D("-5"), None, 0)
    assert t["cost_eur"] is None and t["result_after_cost_eur"] is None
    assert t["cost_usd_per_eur_result"] is None and t["yearly_cost_usd_at_pace"] is None
    assert totals(D("10"), None, D(1), 3)["result_eur"] is None
