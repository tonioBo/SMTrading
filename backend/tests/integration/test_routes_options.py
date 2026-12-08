"""The portal's option chain routes (plan Task 14): 404 «opzioni non attive» while off, the
chain and expirations from Alpaca (faked) while on."""

import httpx
import pytest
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
