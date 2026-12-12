"""The portal's option chain routes (plan Task 14): 404 «opzioni non attive» while off, the
chain and expirations from Alpaca (faked) while on."""

import httpx
import pytest
from general_view import link_real_money
from test_admin_config import admin  # noqa: F401  (the fixture)
from test_mcp_options_tools import EXPIRY, _alpaca

from smtrading.admin import routes_options
from smtrading.connectors.service import update_connector
from smtrading.options import switch


@pytest.fixture(autouse=True)
def _switch_cache(monkeypatch):
    switch.invalidate_options_switch()
    monkeypatch.setattr(routes_options, "http_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_alpaca)))
    yield
    switch.invalidate_options_switch()


async def test_routes_404_when_off(admin):  # noqa: F811
    for path in ("/api/options/AAPL/expirations", f"/api/options/AAPL/chain?expiry={EXPIRY}"):
        r = await admin.client.get(path)
        assert r.status_code == 404, r.text
        assert r.json()["message"] == "opzioni non attive"


async def test_chain_and_expirations_when_on(admin):  # noqa: F811
    async with admin.sm() as s:
        await update_connector(s, "alpaca", config={"key_id": "K", "secret_key": "S"})
        await update_connector(s, "alpaca_options", enabled=True)
        await switch.set_options_switch(s, on=True, actor="t")
        await s.commit()
    switch.invalidate_options_switch()
    r = await admin.client.get("/api/options/aapl/expirations")
    assert r.status_code == 200, r.text
    assert r.json()["expirations"][0]["date"] == EXPIRY
    r = await admin.client.get(f"/api/options/AAPL/chain?expiry={EXPIRY}&right=put")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows"] and body["rows"][0]["put"]["symbol"].startswith("AAPL270115P")
    assert body["rows"][0]["call"] is None


async def test_instrument_overview_says_when_options_are_available(admin):  # noqa: F811
    assert (await admin.client.get("/api/instruments/AAPL/overview")).json()[
        "options_available"] is False
    async with admin.sm() as s:
        await switch.set_options_switch(s, on=True, actor="t")
        await s.commit()
    switch.invalidate_options_switch()
    assert (await admin.client.get("/api/instruments/AAPL/overview")).json()[
        "options_available"] is True
    assert (await admin.client.get("/api/instruments/BTC-USD/overview")).json()[
        "options_available"] is False


async def test_portfolio_positions_in_contracts(admin):  # noqa: F811
    from datetime import date
    from decimal import Decimal as D

    from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
    from smtrading.ledger.models import AccountKind, JournalType
    from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
    from smtrading.options.models import OptionContract
    from smtrading.positions.models import Position

    occ = "AAPL270115C00200000"
    p = (await admin.client.post("/api/portfolios", json={"name": "Opz", "initial_cash": "10000"})).json()
    async with admin.sm() as s:
        s.add(Instrument(symbol=occ, name=occ, asset_class=AssetClass.us_option, market="NASDAQ",
                         currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False,
                         active=True, provider_symbols={}, source=InstrumentSource.auto))
        await s.flush()
        s.add(OptionContract(symbol=occ, underlying="AAPL", root="AAPL", expiry=date(2027, 1, 15),
                             strike=D(200), right="call", style="american", multiplier=100,
                             standard=True, penny=True, tradable=True))
        acct = await get_or_create_account(s, portfolio_id=p["id"], asset=occ, kind=AccountKind.position)
        eq = await get_or_create_account(s, portfolio_id=None, asset=occ, kind=AccountKind.system_equity)
        await post_journal(s, type=JournalType.TRADE, lines=[LineSpec(acct.id, D(300)), LineSpec(eq.id, D(-300))],
                           author_type="system", author_id=None)
        s.add(Position(portfolio_id=p["id"], symbol=occ, qty=D(300), avg_price=D(2)))
        await link_real_money(s, p["id"])  # owner 09/12: «Posizioni aperte» lists the real ones only
        await s.commit()
    admin.qs.set_quote(occ, D("2.30"), D("2.40"), None, provider="alpaca_options")
    rows = (await admin.client.get(f"/api/portfolios/{p['id']}/positions")).json()
    [row] = [r for r in rows if r["symbol"] == occ]
    assert row["option"]["contracts"] == 3 and row["option"]["right"] == "call"
    assert row["option"]["expiry"] == "2027-01-15"
    opened = (await admin.client.get("/api/positions/open")).json()
    [orow] = [r for r in opened["positions"] if r["symbol"] == occ]
    assert orow["option"]["contracts"] == 3 and orow["option"]["dte"] > 0
