"""The options switches (spec opzioni §1): system, profile, portfolio, all off by default."""

from decimal import Decimal
from itertools import product
from types import SimpleNamespace

import pytest

from smtrading.common.errors import SMTError
from smtrading.options import switch
from smtrading.options.switch import OptionsSwitch


class _Session:
    """Answers `scalar` with the stored `app_settings["options"]`, counts the reads."""

    def __init__(self, value=None):
        self.value, self.reads, self.executed = value, 0, []

    async def scalar(self, _stmt):
        self.reads += 1
        return self.value

    async def execute(self, stmt):
        self.executed.append(stmt)


@pytest.fixture(autouse=True)
def _fresh_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


async def test_switch_defaults_off():
    got = await switch.options_switch(_Session(None))
    assert got == OptionsSwitch(on=False, live_on=False, short_covered_on=False)
    assert switch.parse_switch({"on": "yes"}) == OptionsSwitch(False, False, False)
    assert switch.parse_switch({"on": True}).on is True


@pytest.mark.parametrize("system,profile_on,portfolio_on", list(product([False, True], repeat=3)))
async def test_each_level_off_refuses(system, profile_on, portfolio_on):
    session = _Session({"on": system})
    profile = SimpleNamespace(options_enabled=profile_on)
    portfolio = SimpleNamespace(options_enabled=portfolio_on)
    reason = await switch.options_allowed(session, portfolio, profile)
    if system and profile_on and portfolio_on:
        assert reason is None
    elif not system:
        assert reason == "opzioni non attive"
    elif not profile_on:
        assert reason == "il profilo non ammette opzioni"
    else:
        assert reason == "il portafoglio non ammette opzioni"


async def test_missing_profile_refuses():
    reason = await switch.options_allowed(
        _Session({"on": True}), SimpleNamespace(options_enabled=True), None)
    assert reason == "il profilo non ammette opzioni"


async def test_switch_cache_invalidated_on_set():
    session = _Session({"on": False})
    assert (await switch.options_switch(session)).on is False
    session.value = {"on": True}
    assert (await switch.options_switch(session)).on is False  # cached
    assert session.reads == 1
    await switch.set_options_switch(session, on=True, actor="admin@example.com")
    assert session.executed  # written
    assert (await switch.options_switch(session)).on is True
    with pytest.raises(SMTError):
        await switch.set_options_switch(session, on="yes", actor="x")
    with pytest.raises(SMTError):
        await switch.set_options_switch(session, bogus=True, actor="x")


def test_profile_fields_validated():
    ok = switch.clean_option_limits({"options_min_dte": 7, "options_max_dte": 120,
                                     "options_max_premium_trade_eur": "200"})
    assert ok["options_max_premium_trade_eur"] == Decimal(200)
    for bad in ({"options_max_premium_trade_eur": "-1"}, {"options_max_pct": "0"},
                {"options_max_pct": "101"}, {"options_max_contracts_order": 0},
                {"options_min_dte": -1}, {"options_min_dte": 30, "options_max_dte": 10},
                {"options_max_spread_pct": "-5"}, {"options_close_days_before": -1},
                {"options_enabled": "yes"}, {"options_short_covered": True}):
        with pytest.raises(SMTError):
            switch.clean_option_limits(bad)
    # min > max checked against the current values too
    with pytest.raises(SMTError):
        switch.clean_option_limits({"options_min_dte": 200},
                                   current={"options_min_dte": 7, "options_max_dte": 120})
