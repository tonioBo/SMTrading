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
    a = {"statusID": 3, "positions": [{"units": "1", "rate": "10", "conversionRate": "1.10"}]}
    b = {"statusID": 3, "positions": [{"units": "3", "rate": "10", "conversionRate": "1.20"}]}
    assert fill_conversion({"closes": [a, b]}) == D("1.175")


def test_close_without_a_rate_on_one_position_gives_none():
    a = {"statusID": 3, "positions": [{"units": "1", "rate": "10", "conversionRate": "1.10"},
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


# The real lookup of the XDWH.DE buy of 11/12/2026 (order 1667396869, 2 units): the rate is
# `openingData.avgConversionRate`, the USD debited per execution.
XDWH_BUY = {
    "orderId": 1667396869, "requestedAmount": "133.03", "requestedUnits": "2.0",
    "frozenAmount": "133.03", "orderCurrency": 1,
    "asset": {"symbol": "XDWH.DE", "instrumentId": 9999, "currency": "EUR",
              "leverage": 1, "settlementType": "real"},
    "status": {"id": 3, "name": "Filled", "errorCode": None},
    "positionExecutions": [{
        "positionId": 3700000001, "state": "open", "investedAmountCurrency": 1,
        "initialExposureAccountCurrency": "133.03", "initialExposureAssetCurrency": "123.34",
        "addedFunds": "0", "marginAccountCurrency": "133.03", "marginAssetCurrency": "123.34",
        "remainingUnits": "2.0",
        "openingData": {"openTime": "2026-12-11T09:05:00Z", "orderId": 1667396869,
                        "executionTime": "2026-12-11T09:05:00Z", "units": "2.0",
                        "avgPrice": "61.67", "avgConversionRate": "1.07856",
                        "marketSpread": "0.02", "markup": "0", "priceId": 1, "fees": "0",
                        "taxes": "0"}}]}


def test_real_buy_lookup_gives_avg_conversion_rate_and_the_usd_debited():
    from smtrading.brokers.etoro_core import fill_account_amount

    assert fill_conversion(XDWH_BUY) == D("1.07856")
    assert fill_account_amount(XDWH_BUY) == D("133.03")
    # units × price × rate rounds to the same dollars
    assert (D(2) * D("61.67") * D("1.07856")).quantize(D("0.01")) == D("133.03")


def test_account_amount_needs_every_execution_and_never_for_a_close():
    from smtrading.brokers.etoro_core import fill_account_amount

    two = {"positionExecutions": [
        {"marginAccountCurrency": "10.00", "openingData": {"units": "1", "avgConversionRate": "1.1"}},
        {"initialExposureAccountCurrency": "20.00",
         "openingData": {"units": "2", "avgConversionRate": "1.1"}}]}
    assert fill_account_amount(two) == D("30.00")
    two["positionExecutions"][1].pop("initialExposureAccountCurrency")
    assert fill_account_amount(two) is None
    assert fill_account_amount({"closes": [ENEL_CLOSE]}) is None
    assert fill_account_amount({}) is None


def _order(side="buy", filled="0"):
    from smtrading.engine.models import Order, OrderSide, OrderType

    return Order(symbol="XDWH.DE", side=OrderSide(side), type=OrderType.market, qty=D(2),
                 filled_qty=D(filled))


def _bo(raw, avg="61.67"):
    from smtrading.brokers.base import BrokerOrder

    return BrokerOrder("1667396869", "filled", D(2), D(avg), None, raw)


def test_sync_settles_a_buy_at_the_usd_eToro_debited():
    from smtrading.brokers.sync import BrokerSync

    assert BrokerSync._settled_amount(_order(), _bo(XDWH_BUY), D("1.07856")) == D("133.03")


def test_sync_ignores_the_debit_after_a_partial_on_a_sell_or_when_inconsistent():
    import copy

    from smtrading.brokers.sync import BrokerSync

    rate = D("1.07856")
    assert BrokerSync._settled_amount(_order(filled="1"), _bo(XDWH_BUY), rate) is None
    assert BrokerSync._settled_amount(_order(side="sell"), _bo(XDWH_BUY), rate) is None
    odd = copy.deepcopy(XDWH_BUY)
    odd["positionExecutions"][0]["marginAccountCurrency"] = "150.00"  # not this fill
    assert BrokerSync._settled_amount(_order(), _bo(odd), rate) is None


def test_close_rate_only_from_filled_closes():
    filled = {"statusID": 3, "positions": [{"units": "1", "rate": "10", "conversionRate": "1.10"}]}
    pending = {"statusID": 1, "positions": [{"units": "5", "rate": "10", "conversionRate": "1.50"}]}
    assert fill_conversion({"closes": [filled, pending]}) == D("1.10")
    assert fill_conversion({"closes": [pending]}) is None


# --- the settlement of a fill (brokers.sync.settlement_for) -----------------------------


def test_settlement_prefers_etoro_rate_near_the_current_one():
    from smtrading.brokers.sync import settlement_for

    s = settlement_for("USD", D("1.0848"), D("1.07856"), None)
    assert (s.ccy, s.rate, s.broker_rate) == ("USD", D("1.07856"), True)
    assert "1.07856" in s.reason() and "non controllato" not in s.reason()


def test_settlement_uses_etoro_rate_unchecked_without_a_current_one():
    from smtrading.brokers.sync import settlement_for

    s = settlement_for("USD", None, D("1.07856"), D("133.03"))
    assert (s.rate, s.broker_rate, s.paid) == (D("1.07856"), True, D("133.03"))
    assert "non controllato" in s.reason()


def test_settlement_falls_back_to_the_current_rate_flagged():
    from smtrading.brokers.sync import settlement_for

    s = settlement_for("USD", D("1.0848"), None, None)
    assert (s.rate, s.broker_rate) == (D("1.0848"), False)
    s = settlement_for("USD", D("1.0848"), D("1.50"), D("300"))  # far: not eToro's for this fill
    assert (s.rate, s.broker_rate, s.paid) == (D("1.0848"), False, None)


def test_settlement_without_any_rate_waits():
    import pytest

    from smtrading.brokers.sync import settlement_for
    from smtrading.common.errors import ErrorCode, SMTError

    with pytest.raises(SMTError) as e:
        settlement_for("USD", None, None, None)
    assert e.value.code == ErrorCode.PROVIDER_UNAVAILABLE


def test_memo_peek_fx_never_fetches():
    from smtrading.engine.quotesource import FakeQuoteSource, MemoQuoteSource

    memo = MemoQuoteSource(FakeQuoteSource())
    assert memo.peek_fx("EUR", "USD") is None
    memo._fx[("EUR", "USD")] = D("1.08")
    assert memo.peek_fx("eur", "usd") == D("1.08")
    assert memo.peek_fx("USD", "USD") == D(1)
