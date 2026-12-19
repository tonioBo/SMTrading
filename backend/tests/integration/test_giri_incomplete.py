"""18/12/2026: all 12 check runs of the PM started «dubbio» because one strategy on a held symbol (30 symbols, one
of them without bars for a moment) was «dati incompleti» as a whole. The doubt is for a HELD symbol that could
not be evaluated, and (19/12, «non possiamo perdere acquisti o vendite») for any symbol not evaluated in the last
hour of its market. Through the real signals computation (`strategy_signals`), its cached answer and the control."""

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete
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

    async def run(symbols=("ZZENEL.MI", "ZZSPY"), at=NOW, status="dati incompleti", **over):
        await env.decision(portfolio=env.pru, symbols=symbols, ref="STR-503", status="approvata", timeframe="1d",
                           **{"strategy": "rsi_reversion",
                              "params": {"period": 2, "buy_below": 10, "sell_above": 70}, **over})
        items = await env.run()
        assert [x.status for x in items] == [status]  # one symbol without bars: the whole strategy
        body = env.body = _payload(items, at, codes={env.pru.id: "ZZP"})
        f = await read_facts(s, Cached(body), FakeMarketData(), pm.id, PORTFOLIO_MANAGER,
                             since=at - timedelta(hours=1), seen_news=set(), now=at, seen_entries={})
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
    """The exit must not be lost with the doubt."""
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(RISING))  # RSI above 70
    v = await run()
    assert v.go and v.perche == "controllo"
    assert [r.dto() for r in v.reasons] == [{
        "codice": "uscita", "testo": "segnale d'uscita su un titolo tenuto: ZZP ZZENEL.MI (STR-503, dati incompleti)"}]


async def test_the_pm_tool_gives_the_exit_and_names_what_is_missing(control):
    """get_active_signals on the same cached answer."""
    from smtrading.mcp.tools_signals import active_signals

    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(RISING))
    await run()
    [p] = active_signals(env.body, {str(env.pru.id): env.pru})["portfolios"]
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


NY_LAST_HOUR = datetime(2026, 12, 24, 17, 5, tzinfo=UTC)  # 18:05 Rome, New York closes at 19:00
NY_OPEN = datetime(2026, 12, 23, 17, 5, tzinfo=UTC)  # the same run the day before: close at 22:00


async def test_the_entry_of_an_evaluated_symbol_starts_the_run(control):
    """Revisione 19/12: held and evaluated without an exit, another symbol unread, a third with an entry. The
    entry was withheld and, with the doubt gone, the run was skipped."""
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(FALLING))
    env.qs.set_bars("ZZSPY", _bars(FALLING))  # RSI below 10
    v = await run(("ZZENEL.MI", "ZZSPY", "ZZQQQ"), at=NY_OPEN)
    assert v.go and v.perche == "controllo"
    assert [r.dto() for r in v.reasons] == [{
        "codice": "ingresso", "testo": "segnale d'ingresso con posto libero: ZZP ZZSPY (STR-503, dati incompleti)"}]


@pytest.mark.parametrize("at,go", [(NY_OPEN, False), (NY_LAST_HOUR, True)])
async def test_an_unread_symbol_in_its_last_hour_is_a_doubt(control, at, go):
    """The entry may be on the very symbol that could not be read: the run where the PM buys starts."""
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(FALLING))
    v = await run(at=at)
    assert v.go is go, v.reasons
    if go:
        named = "titoli non valutati nell'ultima ora della loro borsa: ZZP STR-503: ZZSPY"
        assert v.perche == "dubbio" and named in v.reasons[-1].text


async def test_a_symbol_not_in_the_catalog_is_a_doubt(control):
    """Its market is not known: whether it is the hour to buy cannot be told."""
    env, run = control  # noqa: F811
    env.qs.set_bars("ZZENEL.MI", _bars(FALLING))
    v = await run(("ZZENEL.MI", "ZZNOPE"), at=NY_OPEN)
    assert v.go and v.perche == "dubbio" and "ZZNOPE" in v.reasons[-1].text


@pytest.mark.parametrize("status,over", [
    ("dati incompleti", {"params": {"period": "x"}}),
    ("non supportata", {"strategy": "buy_and_hold", "params": {}}),
])
async def test_a_held_symbol_of_a_strategy_that_cannot_be_computed_is_a_doubt(control, status, over):
    _, run = control
    v = await run(at=NY_OPEN, status=status, **over)
    assert v.go and v.perche == "dubbio"
    assert "titoli tenuti non valutati: ZZP STR-503: ZZENEL.MI" in v.reasons[-1].text
    # no symbol of it held: no doubt
    v = await run(("ZZSPY",), at=NY_OPEN, status=status, **over)
    assert not v.go and v.controlli["strategie_incomplete"] == ["ZZP STR-503: ZZSPY"]


async def test_a_strategy_without_known_symbols_is_a_doubt_with_positions(control):
    env, run = control  # noqa: F811
    v = await run((), at=NY_OPEN)
    assert v.go and v.perche == "dubbio" and "ZZP STR-503: titoli non noti" in v.reasons[-1].text
    await env.s.execute(delete(Position))
    v = await run((), at=NY_OPEN)
    assert not v.go, v.reasons
