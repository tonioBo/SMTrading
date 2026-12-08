"""The option MCP tools on the live fixture server (plan Task 12): hidden and unknown with
the switch off, listed for an agent without a role only with it on; contracts ↔ qty × 100;
place_order on an OCC symbol points to place_option_order; get_positions in contracts;
close_position on an option is a day limit at the bid."""

import json
import uuid
from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents import service as agents
from smtrading.common.db import make_engine
from smtrading.connectors.service import update_connector
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.mcp import tools_options
from smtrading.mcp.tools_options import OPTIONS_TOOLS
from smtrading.options import switch
from smtrading.options.models import OptionContract
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed

D = Decimal
OCC = "AAPL270115C00200000"
EXPIRY = "2027-01-15"


class _Db:
    def __init__(self, url: str) -> None:
        self.engine = make_engine(url)

    async def __aenter__(self) -> AsyncSession:
        self.session = AsyncSession(self.engine, expire_on_commit=False)
        return self.session

    async def __aexit__(self, *exc) -> None:
        await self.session.close()
        await self.engine.dispose()


def _sym(right: str, strike: int) -> str:
    return f"AAPL270115{'C' if right == 'call' else 'P'}{strike * 1000:08d}"


def _alpaca(req: httpx.Request) -> httpx.Response:
    strikes = range(180, 225, 5)
    if req.url.path == "/v2/options/contracts":
        rows = [{"symbol": _sym(r, k), "expiration_date": EXPIRY, "type": r,
                 "strike_price": str(k), "underlying_symbol": "AAPL", "tradable": True,
                 "open_interest": "10", "ppind": True, "multiplier": "100", "size": "100"}
                for r in ("call", "put") for k in strikes
                if req.url.params.get("type") in (None, r)]
        return httpx.Response(200, json={"option_contracts": rows, "next_page_token": None})
    if req.url.path.startswith("/v2/options/contracts/"):
        sym = req.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json={
            "symbol": sym, "expiration_date": EXPIRY, "type": "call", "strike_price": "200",
            "underlying_symbol": "AAPL", "tradable": True, "ppind": True,
            "multiplier": "100", "size": "100", "style": "american"})
    if req.url.path == "/v1beta1/options/snapshots/AAPL":
        snaps = {_sym(r, k): {"latestQuote": {"bp": 4.0, "ap": 4.2, "t": "2026-12-08T15:59:00Z"},
                              "greeks": {"delta": 0.5, "gamma": 0.02, "theta": -0.05,
                                         "vega": 0.3, "rho": 0.1},
                              "impliedVolatility": 0.3}
                 for r in ("call", "put") for k in strikes
                 if req.url.params.get("type") in (None, r)}
        return httpx.Response(200, json={"snapshots": snaps, "next_page_token": None})
    return httpx.Response(404, json={})


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


async def _raw_call(url: str, token: str, tool: str, args: dict):
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    async with (
        create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http,
        streamable_http_client(url, http_client=http) as (read, write),
        ClientSession(read, write) as cs,
    ):
        await cs.initialize()
        result = await cs.call_tool(tool, args)
    return result.is_error, "".join(c.text for c in result.content if c.type == "text")


@pytest.fixture
async def env(mcp_server, mcp_call, monkeypatch):
    qs = mcp_server.qs
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"))
    qs.set_quote(OCC, D("2.30"), D("2.40"), None, provider="alpaca_options")
    async with _Db(mcp_server.db_url) as s:
        await run_seed(s)
        await update_connector(s, "alpaca", config={"key_id": "K", "secret_key": "S"})
        await update_connector(s, "alpaca_options", enabled=True)
        prof = RiskProfile(name=f"O-{uuid.uuid4().hex[:6]}", options_enabled=True,
                           options_max_premium_trade_eur=D(1000))
        s.add(prof)
        await s.flush()
        demo = await s.get(Portfolio, mcp_server.demo_id)
        demo.risk_profile_id, demo.options_enabled = prof.id, True
        await s.commit()
    monkeypatch.setattr(tools_options, "http_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_alpaca)))

    async def call(tool, args=None):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args or {})

    return {"call": call, "pid": str(mcp_server.demo_id), "server": mcp_server}


async def _switch(mcp_server, on: bool) -> None:
    async with _Db(mcp_server.db_url) as s:
        await switch.set_options_switch(s, on=on, actor="t")
        await s.commit()
    switch.invalidate_options_switch()


async def _contract(mcp_server) -> None:
    async with _Db(mcp_server.db_url) as s:
        s.add(Instrument(symbol=OCC, name=OCC, asset_class=AssetClass.us_option, market="NASDAQ",
                         currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False,
                         active=True, provider_symbols={}, source=InstrumentSource.auto))
        await s.flush()
        s.add(OptionContract(symbol=OCC, underlying="AAPL", root="AAPL", expiry=date(2027, 1, 15),
                             strike=D(200), right="call", style="american", multiplier=100,
                             standard=True, penny=True, tradable=True))
        await s.commit()


async def _hold(mcp_server, qty: int) -> None:
    async with _Db(mcp_server.db_url) as s:
        pid = mcp_server.demo_id
        acct = await get_or_create_account(s, portfolio_id=pid, asset=OCC, kind=AccountKind.position)
        eq = await get_or_create_account(s, portfolio_id=None, asset=OCC,
                                         kind=AccountKind.system_equity)
        await post_journal(s, type=JournalType.TRADE,
                           lines=[LineSpec(acct.id, D(qty)), LineSpec(eq.id, D(-qty))],
                           author_type="system", author_id=None)
        s.add(Position(portfolio_id=pid, symbol=OCC, qty=D(qty), avg_price=D("2.00")))
        await s.commit()


async def test_options_tools_unknown_when_off(env, mcp_list_tools):
    srv = env["server"]
    assert not set(OPTIONS_TOOLS) & set(await mcp_list_tools(srv.url, srv.token))
    unknown = await _raw_call(srv.url, srv.token, "no_such_tool", {})
    for name in OPTIONS_TOOLS:
        got = await _raw_call(srv.url, srv.token, name, {"underlying": "AAPL"})
        assert got == (unknown[0], unknown[1].replace("no_such_tool", name))


async def test_tools_listed_when_on_for_roleless_agent_only(env, mcp_list_tools):
    srv = env["server"]
    async with _Db(srv.db_url) as s:
        _, rm_token = await agents.create_agent(s, "Risk Manager")
        await s.commit()
    await _switch(srv, True)
    assert set(OPTIONS_TOOLS) <= set(await mcp_list_tools(srv.url, srv.token))
    assert not set(OPTIONS_TOOLS) & set(await mcp_list_tools(srv.url, rm_token))
    is_error, text = await _raw_call(srv.url, rm_token, "get_option_expirations",
                                     {"underlying": "AAPL"})
    assert is_error and json.loads(text)["code"] == "FORBIDDEN"


async def test_chain_and_expirations_when_on(env):
    await _switch(env["server"], True)
    is_error, exp = await env["call"]("get_option_expirations", {"underlying": "aapl"})
    assert not is_error, exp
    assert exp["underlying"] == "AAPL" and exp["expirations"][0]["date"] == EXPIRY
    is_error, ch = await env["call"]("get_option_chain",
                                     {"underlying": "AAPL", "expiry": EXPIRY, "right": "call"})
    assert not is_error, ch
    assert ch["rows"] and ch["rows"][0]["call"]["symbol"].startswith("AAPL270115C")
    assert ch["indicative"] is True


async def test_place_order_on_occ_points_to_option_tool(env):
    args = {"portfolio_id": env["pid"], "symbol": OCC, "side": "buy", "type": "limit",
            "qty": "100", "limit_price": "2.20", "tif": "day"}
    is_error, off = await env["call"]("place_order", args)
    assert is_error and off["code"] == "OPTIONS_DISABLED" and "non attive" in off["message"]
    await _contract(env["server"])
    await _switch(env["server"], True)
    for tool in ("place_order", "preview_order"):
        a = {k: v for k, v in args.items() if tool == "place_order" or k != "tif"}
        is_error, err = await env["call"](tool, a)
        assert is_error, err
        assert err["code"] == "INVALID_ORDER" and "place_option_order" in err["message"]


async def test_mcp_contracts_round_trip(env):
    await _contract(env["server"])
    await _switch(env["server"], True)
    base = {"portfolio_id": env["pid"], "symbol": OCC, "contracts": 2,
            "action": "buy_to_open", "limit_price": "2.20"}
    is_error, pv = await env["call"]("preview_option_order", base)
    assert not is_error and pv["ok"] is True, pv
    assert pv["contracts"] == 2 and D(pv["premium_total"]) == D(440)
    assert D(pv["breakeven"]) == D("202.20") and D(pv["max_loss"]) == D(440)
    assert pv["dte"] > 0 and pv["indicative"] is True and pv["right"] == "call"
    is_error, o = await env["call"]("place_option_order", base)
    assert not is_error, o
    assert D(o["qty"]) == D(200) and o["contracts"] == 2 and o["tif"] == "day"
    is_error, again = await env["call"]("get_order", {"order_id": o["id"]})
    assert D(again["qty"]) / 100 == 2


async def test_option_order_needs_a_limit_to_open(env):
    await _contract(env["server"])
    await _switch(env["server"], True)
    is_error, err = await env["call"]("place_option_order", {
        "portfolio_id": env["pid"], "symbol": OCC, "contracts": 1, "action": "buy_to_open"})
    assert is_error and err["details"]["field"] == "limit_price"


async def test_positions_show_contracts(env):
    await _contract(env["server"])
    await _hold(env["server"], 200)
    await _switch(env["server"], True)
    is_error, rows = await env["call"]("get_positions", {"portfolio_id": env["pid"]})
    assert not is_error, rows
    [row] = [r for r in rows if r["symbol"] == OCC]
    assert row["contracts"] == 2 and row["expiry"] == EXPIRY and row["right"] == "call"
    assert D(row["strike"]) == D(200) and row["dte"] > 0


async def test_close_position_on_option_is_a_day_limit_at_the_bid(env):
    await _contract(env["server"])
    await _hold(env["server"], 200)
    await _switch(env["server"], True)
    is_error, o = await env["call"]("close_position", {"portfolio_id": env["pid"], "symbol": OCC})
    assert not is_error, o
    assert (o["side"], o["type"], D(o["limit_price"]), D(o["qty"]), o["tif"]) == (
        "sell", "limit", D("2.30"), D(200), "day")


async def test_agents_catalog_fingerprint_follows_the_switch(env):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from smtrading.mcp.catalog import current_catalog_fingerprint, tool_catalog_fingerprint

    engine = make_engine(env["server"].db_url)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        off = await current_catalog_fingerprint(sm)
        assert off == await tool_catalog_fingerprint()
        await _switch(env["server"], True)
        on = await current_catalog_fingerprint(sm)
        assert on != off and on == await tool_catalog_fingerprint(True)
    finally:
        await engine.dispose()
