"""The calendar timeout grows with the symbols of the group (one Yahoo call per symbol)."""

import smtrading.marketdata.router as router_mod


def test_calendar_timeout_scales_with_symbols():
    per = router_mod.CALENDAR_TIMEOUT_PER_SYMBOL_S
    assert router_mod._calendar_timeout(1) == router_mod.PROVIDER_TIMEOUT_S
    assert router_mod._calendar_timeout(23) == max(router_mod.PROVIDER_TIMEOUT_S, per * 23)
    # the 23 European symbols of the 07/12 failure get far more than the old 10 s
    assert router_mod._calendar_timeout(23) >= 60


def test_quote_batch_timeout_unchanged():
    assert router_mod._batch_timeout(1) == 10 and router_mod._batch_timeout(7) == 14
