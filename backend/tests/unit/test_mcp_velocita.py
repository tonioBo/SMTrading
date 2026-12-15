"""Revisione velocità 15/12/2026: the MCP calls within Paperclip's ~10 s.

- run_tool's general cap: past CAP_S a clear Italian «riprova» error, the call going on in the
  background (never cut half way);
- check_tradable / get_quote: the unknown symbols discovered together (one catalog read, at
  most DISCOVER_CONCURRENCY at a time) within a cap, the broker asked within CHECK_CAP_S;
- get_active_signals: the cache kept warm in the agents' hours (SignalsWarmer).
"""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest

from smtrading.admin import routes_signals as rs
from smtrading.brokers.tradable import Tradability, buyable
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.mcp import instruments as mi
from smtrading.mcp import runtime as rt
from smtrading.mcp import tools_orders as to
from smtrading.mcp.auth import current_agent


class _Session:
    def __init__(self, known=()):
        self.known = set(known)
        self.committed = 0

    async def scalars(self, stmt):
        return [s for s in stmt.compile().params.get("symbol_1", []) if s in self.known]

    async def scalar(self, stmt):
        return "agente"

    async def commit(self):
        self.committed += 1


def _sessionmaker(session=None):
    @asynccontextmanager
    async def make():
        yield session or _Session()
    return make


@pytest.fixture
def runtime():
    prev = rt.get_runtime_or_none()
    r = rt.McpRuntime(_sessionmaker(), None, None, None)
    rt.set_runtime(r)
    yield r
    rt.set_runtime(prev)


# --- run_tool's cap ------------------------------------------------------------------------


@pytest.fixture
def audited(monkeypatch, runtime):
    rows = []

    async def audit(runtime, agent_id, method, params, outcome, latency_ms):
        rows.append((method, outcome, latency_ms))

    monkeypatch.setattr(rt, "_audit", audit)
    token = current_agent.set(uuid.uuid4())
    yield rows
    current_agent.reset(token)


async def test_a_call_past_the_cap_answers_riprova_and_goes_on(monkeypatch, audited):
    finished = []

    async def slow(runtime, agent_id, fn, commit_on_error):
        await asyncio.sleep(0.3)
        finished.append(True)
        return {"ok": True}

    monkeypatch.setattr(rt, "_execute", slow)
    monkeypatch.setattr(rt, "CAP_S", 0.05)
    res = await rt.run_tool("get_macro", {}, None)
    assert res.is_error
    body = json.loads(res.content[0].text)
    assert body["code"] == "PROVIDER_UNAVAILABLE" and body["details"] == {"reason": "slow", "cap_s": 0.05}
    assert "Riprova tra circa un minuto" in body["message"] and "0,05 s" in body["message"]
    assert audited == [("get_macro", "TIMEOUT", audited[0][2])] and audited[0][2] < 300
    assert len(rt._late) == 1 and finished == []  # not cancelled: it goes on
    await asyncio.gather(*list(rt._late))
    assert finished == [True] and not rt._late


@pytest.mark.parametrize("method", [
    "place_order", "place_bracket_order", "place_oco_order", "place_option_order",
    "modify_order", "cancel_order", "cancel_all_orders", "close_position",
    "close_all_positions", "set_trading_halt", "send_telegram", "log_decision",
    "create_alert", "add_to_watchlist", "run_backtest",
])
async def test_a_tool_that_acts_is_never_cut_by_the_cap(monkeypatch, audited, method):
    """Rilettura 15/12 point 3: past the cap an order went on in the background while the
    agent read «slow» and could send it again (a second real order). A tool that acts has
    no cap: its real outcome, however late, is the answer."""
    async def slow(runtime, agent_id, fn, commit_on_error):
        await asyncio.sleep(0.2)
        return {"order_id": "o-1"}

    monkeypatch.setattr(rt, "_execute", slow)
    monkeypatch.setattr(rt, "CAP_S", 0.05)
    res = await rt.run_tool(method, {}, None, cap_s=0.05)
    assert not res.is_error and json.loads(res.content[0].text) == {"order_id": "o-1"}
    assert [o for _, o, _ in audited] == ["ok"] and not rt._late


async def test_a_late_refusal_of_a_tool_that_acts_is_its_answer(monkeypatch, audited):
    async def slow(runtime, agent_id, fn, commit_on_error):
        await asyncio.sleep(0.2)
        raise SMTError(ErrorCode.INSUFFICIENT_BUYING_POWER, "no")

    monkeypatch.setattr(rt, "_execute", slow)
    monkeypatch.setattr(rt, "CAP_S", 0.05)
    res = await rt.run_tool("place_order", {}, None)
    assert json.loads(res.content[0].text)["code"] == "INSUFFICIENT_BUYING_POWER"
    assert [o for _, o, _ in audited] == ["INSUFFICIENT_BUYING_POWER"] and not rt._late


@pytest.mark.parametrize("method", ["get_quote", "list_orders", "get_order", "preview_order",
                                    "check_tradable", "get_positions"])
def test_read_only_tools_keep_the_cap(method):
    assert not rt.acts(method)


async def test_a_call_within_the_cap_is_unchanged(monkeypatch, audited):
    async def quick(runtime, agent_id, fn, commit_on_error):
        return {"x": 1}

    async def refused(runtime, agent_id, fn, commit_on_error):
        raise SMTError(ErrorCode.NOT_FOUND, "nessuno")

    monkeypatch.setattr(rt, "_execute", quick)
    res = await rt.run_tool("get_quote", {}, None)
    assert not res.is_error and json.loads(res.content[0].text) == {"x": 1}
    monkeypatch.setattr(rt, "_execute", refused)
    res = await rt.run_tool("get_quote", {}, None)
    assert json.loads(res.content[0].text)["code"] == "NOT_FOUND"
    assert [o for _, o, _ in audited] == ["ok", "NOT_FOUND"]
    assert rt.CAP_S == 8.5


def test_the_tools_own_caps_stay_below_the_general_one():
    from smtrading.mcp import tools_datasources, tools_signals

    assert tools_signals.WAIT_S + 0.5 <= rt.CAP_S
    assert to.CHECK_CAP_S + 0.5 <= rt.CAP_S and mi.DISCOVER_CAP_S < to.CHECK_CAP_S
    assert tools_datasources.SECTION_CAP_S < rt.CAP_S < 10


# --- discovery of many symbols -------------------------------------------------------------


class _Ctx:
    def __init__(self, known=()):
        self.session = _Session(known)
        self.agent_id = uuid.uuid4()
        self.redis = None
        self.router = object()


async def test_unknown_symbols_are_discovered_together_within_the_cap(monkeypatch, runtime):
    running, peak, asked = 0, 0, []

    async def discover(session, router, sym, **kw):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        asked.append(sym)
        try:
            await asyncio.sleep(0.05 if sym != "SLOW" else 3.0)
            if sym == "BAD.XX":
                raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, "non trovato", {"symbol": sym})
        finally:
            running -= 1

    async def no_dispatch(session, redis):
        return None

    monkeypatch.setattr(mi, "discover", discover)
    monkeypatch.setattr(mi, "dispatch_post_commit", no_dispatch)
    syms = [f"E{i}.DE" for i in range(10)] + ["BAD.XX", "SLOW", "AAPL", "e0.de"]
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    refused, pending = await mi.discover_many(_Ctx(known={"AAPL"}), syms, cap_s=0.3)
    took = loop.time() - t0
    assert took < 1.5  # ten at 0.05 s, four at a time; SLOW (3 s) left past the 0.3 s cap
    assert peak == mi.DISCOVER_CONCURRENCY
    assert sorted(asked) == sorted({*(f"E{i}.DE" for i in range(10)), "BAD.XX", "SLOW"})  # once each
    assert set(refused) == {"BAD.XX"} and refused["BAD.XX"].code == ErrorCode.SYMBOL_NOT_FOUND
    assert pending == {"SLOW"}
    await asyncio.gather(*list(mi._discovering))  # it ends in the background
    assert not mi._discovering


async def test_an_unexpected_discovery_error_is_raised(monkeypatch, runtime):
    async def discover(session, router, sym, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(mi, "discover", discover)
    with pytest.raises(RuntimeError):
        await mi.discover_many(_Ctx(), ["NEW1"], cap_s=1)


# --- check_tradable within its cap ---------------------------------------------------------


async def test_check_tradable_answers_within_its_cap(monkeypatch, runtime):
    from smtrading.brokers import tradability

    pid = uuid.uuid4()
    calls = []

    async def portfolio(ctx, portfolio_id, perm):
        return pid

    async def discovering(ctx, syms, *, cap_s):
        assert cap_s == mi.DISCOVER_CAP_S
        return {}, {"NEW.DE"}

    async def tradable(session, sm, redis, p, symbols, *, network=True, **kw):
        calls.append(network)
        if network:
            await asyncio.sleep(0.5)
        return {"AAPL": buyable(), "SPY": Tradability(None, code="unknown"), "NEW.DE": Tradability(
            False, False, False, None, None, "not_in_catalog")}

    monkeypatch.setattr(to, "_portfolio", portfolio)
    monkeypatch.setattr(to, "discover_many", discovering)
    monkeypatch.setattr(tradability, "portfolio_tradability", tradable)
    monkeypatch.setattr(to, "CHECK_CAP_S", 0.1)
    ctx = _Ctx()
    got = await to._check_tradable(ctx, str(pid), ["AAPL", "SPY", "NEW.DE"])
    assert calls == [True, False]  # the broker's check past the cap, then the cache only
    assert got["AAPL"]["tradable"] is True
    # still being discovered: not «strumento non trovato» but unknown, retry later
    assert got["NEW.DE"]["tradable"] is None and "riprova" in got["NEW.DE"]["reason"]
    assert len(to._checking) == 1
    await asyncio.gather(*list(to._checking))
    assert not to._checking


# --- get_active_signals' cache kept warm ---------------------------------------------------


@pytest.fixture
def warm(monkeypatch):
    state = {"body": None, "strategies": {uuid.uuid4()}, "refreshed": 0}

    async def cached(redis):
        return state["body"]

    async def strategies(session, now):
        return state["strategies"]

    def refresh(sm, router_, redis):
        state["refreshed"] += 1

    monkeypatch.setattr(rs, "cached_signals", cached)
    monkeypatch.setattr(rs, "portfolios_with_strategies", strategies)
    monkeypatch.setattr(rs, "_refresh_soon", refresh)
    return state


@pytest.mark.parametrize(("rome_hour", "age_s", "strategies", "expected"), [
    (9, None, True, True),       # cold in the agents' hours: computed
    (9, 5 * 60, True, True),     # stale: recomputed before it expires
    (9, 30, True, False),        # fresh (an open tab): left alone
    (23, 20 * 60, True, True),
    (3, None, True, False),      # the night: nobody calls
    (9, None, False, False),     # no strategy anywhere: nothing to compute
])
async def test_signals_kept_warm_in_the_agents_hours(warm, rome_hour, age_s, strategies, expected):
    now = datetime(2026, 12, 15, rome_hour - 1, 0, tzinfo=UTC)  # winter: Rome = UTC + 1
    if age_s is not None:
        warm["body"] = {"as_of": (now - timedelta(seconds=age_s)).isoformat(), "portfolios": []}
    if not strategies:
        warm["strategies"] = set()
    w = rs.SignalsWarmer(_sessionmaker(), object(), None, clock=lambda: now)
    assert await w.tick() is expected
    assert warm["refreshed"] == int(expected)


def test_warm_period_and_keep_leave_no_cold_gap():
    # a tick every WARM_EVERY_S recomputes (16-47 s) long before the answer expires
    assert rs.WARM_EVERY_S + 60 < rs.KEEP_S
