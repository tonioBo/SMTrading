"""18/12/2026: all 12 check runs of the PM started «dubbio» because one strategy on a held symbol (30 symbols, one
of them without bars for a moment) was «dati incompleti» as a whole. The doubt is for a HELD symbol that could
not be evaluated. Through the real signals computation (`strategy_signals`), its cached answer and the control."""

import json
import logging
from datetime import timedelta

import pytest
from tests.integration.test_signals import NOW, D, _bars, env  # noqa: F401  (env: fixture)

from smtrading.admin.routes_signals import _payload
from smtrading.agents import service as agents
from smtrading.engine.quotesource import FakeMarketData
from smtrading.giri.controllo import decide, read_facts
from smtrading.giri.routines import PORTFOLIO_MANAGER
from smtrading.positions.models import Position

FALLING = list(range(160, 130, -1))
RISING = list(range(100, 130))


class Cached:
    def __init__(self, body):
        self.body = body

    async def get(self, key):
        return json.dumps(self.body)


@pytest.fixture
async def control(env):  # noqa: F811
    s = env.s
    env.pru.code = "ZZP"
    pm, _ = await agents.create_agent(s, "PM SMT-incomplete")
    await agents.assign_portfolio(s, pm.id, env.pru.id, "trade")
    s.add(Position(portfolio_id=env.pru.id, symbol="ZZENEL.MI", qty=D(2), avg_price=D(100)))
    await env.decision(portfolio=env.pru, symbols=["ZZENEL.MI", "ZZSPY"], ref="STR-503", status="approvata",
                       strategy="rsi_reversion", timeframe="1d",
                       params={"period": 2, "buy_below": 10, "sell_above": 70})

    async def run():
        items = await env.run()
        assert [x.status for x in items] == ["dati incompleti"]  # one symbol without bars: the whole strategy
        body = _payload(items, NOW, codes={env.pru.id: "ZZP"})
        f = await read_facts(s, Cached(body), FakeMarketData(), pm.id, PORTFOLIO_MANAGER,
                             since=NOW - timedelta(hours=1), seen_news=set(), now=NOW, seen_entries={})
        return decide(PORTFOLIO_MANAGER, f)

    return env, run


async def test_another_symbol_missing_is_no_doubt(control):
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(FALLING))  # held, evaluated: no exit; ZZSPY has no bars
    v = await run()
    assert not v.go and v.perche == "niente", v.reasons
    assert v.controlli["sezioni_fallite"] == []
    assert v.controlli["strategie_incomplete"] == ["ZZP STR-503: ZZSPY"]


async def test_the_exit_of_the_held_symbol_still_starts_the_run(control):
    """get_active_signals gives nothing of an incomplete strategy: its exit must not be lost with the doubt."""
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(RISING))  # RSI above 70
    v = await run()
    assert v.go and v.perche == "controllo"
    assert [r.dto() for r in v.reasons] == [{
        "codice": "uscita", "testo": "segnale d'uscita su un titolo tenuto: ZZP ZZENEL.MI (STR-503, dati incompleti)"}]


async def test_the_pm_tool_gives_the_exit_and_names_what_is_missing(control):
    """get_active_signals on the same cached answer."""
    from smtrading.mcp.tools_signals import active_signals

    env, _ = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(RISING))
    body = _payload(await env.run(), NOW)
    [p] = active_signals(body, {str(env.pru.id): env.pru})["portfolios"]
    [x] = p["signals"]
    assert (x["side"], x["symbol"], x["strategy_id"], x["held"], x["incomplete"]) == (
        "exit", "ZZENEL.MI", "STR-503", True, True)
    assert p["not_evaluated_strategies"] == [{
        "strategy_id": "STR-503", "status": "dati incompleti", "symbols": ["ZZSPY"], "held": []}]


async def test_a_held_symbol_not_evaluated_starts_and_is_named(control, caplog):
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZSPY", _bars(FALLING))
    with caplog.at_level(logging.WARNING, logger="smtrading.giri.controllo"):
        v = await run()
    assert v.go and v.perche == "dubbio" and v.controlli["sezioni_fallite"] == ["segnali"]
    named = "titoli tenuti non valutati: ZZP STR-503: ZZENEL.MI"
    assert v.reasons[-1].text == f"controllo incompleto (segnali: {named}): il giro parte"
    assert named in caplog.text
