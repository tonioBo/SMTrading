"""The broker's conversion rate of an eToro fill (instrument currency -> account USD),
read from the order data the sync already has: the close orders' `positions[].conversionRate`
(seen on the real ENEL.MI close, 08/12/2026) and, for openings, the lookup's
`positionExecutions[].openingData` when it carries one. Never reaches the network."""

from decimal import Decimal

from smtrading.brokers.etoro_core import fill_conversion

D = Decimal

ENEL_CLOSE = {"orderID": 1664585123, "statusID": 3, "instrumentID": 1282, "proceeds": "9.84",
              "positions": [{"positionID": 3656459371, "rate": "9.992", "units": "1.0",
                             "conversionRate": "1.08472", "amount": "10.84"}]}


def test_close_rate_read_from_its_positions():
    assert fill_conversion({"closes": [ENEL_CLOSE]}) == D("1.08472")


def test_close_rate_weighted_by_units_across_closes():
    a = {"positions": [{"units": "1", "rate": "10", "conversionRate": "1.10"}]}
    b = {"positions": [{"units": "3", "rate": "10", "conversionRate": "1.20"}]}
    assert fill_conversion({"closes": [a, b]}) == D("1.175")


def test_close_without_a_rate_on_one_position_gives_none():
    a = {"positions": [{"units": "1", "rate": "10", "conversionRate": "1.10"},
                       {"units": "1", "rate": "10"}]}
    assert fill_conversion({"closes": [a]}) is None


def test_opening_rate_from_the_lookup():
    data = {"orderId": 5, "positionExecutions": [
        {"positionId": 1, "openingData": {"units": "2", "avgPrice": "60.5",
                                          "conversionRate": "1.1702"}}]}
    assert fill_conversion(data) == D("1.1702")
    data["positionExecutions"][0]["openingData"] = {
        "units": "2", "avgPrice": "60.5", "openConversionRate": "1.1703"}
    assert fill_conversion(data) == D("1.1703")


def test_opening_without_a_rate_gives_none():
    data = {"positionExecutions": [{"openingData": {"units": "2", "avgPrice": "60.5"}}]}
    assert fill_conversion(data) is None
    assert fill_conversion({}) is None
    assert fill_conversion({"closes": []}) is None


def test_invalid_rates_give_none():
    for bad in ("0", "-1", "abc", None, "NaN", True):
        data = {"positionExecutions": [{"openingData": {"units": "1", "conversionRate": bad}}]}
        assert fill_conversion(data) is None, bad
