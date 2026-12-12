# ruff: noqa: F811  (the `admin` fixture of test_admin_config, imported then requested)
"""The phase-1 options cycle end to end, simulated, with Alpaca faked (plan Task 16):
switches on → chain → contract → preview → buy 2 contracts → valuation → fees per
contract → switch off (only sell-to-close, catalog back to frozen) → switch on → close the
day before expiry → event, journal, Telegram."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from test_admin_config import _portfolio, admin  # noqa: F401
from test_mcp_options_tools import _alpaca

from smtrading.admin import routes_options
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.service import update_connector
from smtrading.engine.models import Fill, OrderSide, OrderStatus, OrderType, TimeInForce
from smtrading.engine.service import PlaceOrderRequest, place_order, preview_order
from smtrading.mcp.catalog import current_catalog_fingerprint, tool_catalog_fingerprint
from smtrading.options import expiry, switch
from smtrading.options.contracts import contracts_client, ensure_contract
from smtrading.options.models import OptionEvent
from smtrading.performance.journal import trade_rows
from smtrading.portfolios.models import Portfolio, live_portfolio_ids
from smtrading.positions import open_view
from smtrading.positions.open_view import open_positions
from smtrading.risk.models import RiskProfile
from smtrading.telegram.models import TelegramOutbox
from smtrading.valuation.service import value_portfolio

D = Decimal
OCC = "AAPL270115C00200000"
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # Wednesday 11:00 New York
DAY_BEFORE = datetime(2027, 1, 14, 20, 30, tzinfo=UTC)  # Thursday 15:30 New York


@pytest.fixture(autouse=True)
def _switch_cache(monkeypatch):
    switch.invalidate_options_switch()
    monkeypatch.setattr(routes_options, "http_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_alpaca)))
    yield
    switch.invalidate_options_switch()


def _fake_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(_alpaca))


async def _switch(admin, on: bool) -> None:
    async with admin.sm() as s:
        await switch.set_options_switch(s, on=on, actor="t")
        await s.commit()
    switch.invalidate_options_switch()


def _req(pid, side, qty, limit, **kw) -> PlaceOrderRequest:
    return PlaceOrderRequest(portfolio_id=pid, symbol=OCC, side=side, type=OrderType.limit,
                             tif=TimeInForce.day, qty=D(qty), limit_price=D(limit),
                             source="admin", **kw)


async def test_options_cycle_simulated(admin):
    c, qs = admin.client, admin.qs
    qs.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"), ts=NOW)
    qs.set_quote(OCC, D("2.30"), D("2.40"), None, ts=NOW, provider="alpaca_options")

    # off: nothing to see, the agents' catalog is today's (frozen: test_mcp_catalog_frozen)
    off = await tool_catalog_fingerprint()
    assert (await c.get("/api/options/AAPL/expirations")).status_code == 404
    assert await current_catalog_fingerprint(admin.sm) == off

    # the switches: system, connector, profile, portfolio; a per-contract fee
    pf = await _portfolio(c)
    pid = uuid.UUID(pf["id"])
    async with admin.sm() as s:
        await update_connector(s, "alpaca", config={"key_id": "K", "secret_key": "S"})
        await update_connector(s, "alpaca_options", enabled=True)
        prof = RiskProfile(name=f"Opzioni prova {uuid.uuid4().hex[:4]}", options_enabled=True,
                           options_max_premium_trade_eur=D(1000))
        s.add(prof)
        await s.flush()
        p = await s.get(Portfolio, pid)
        p.risk_profile_id, p.options_enabled = prof.id, True
        await s.commit()
    await _switch(admin, True)
    assert await current_catalog_fingerprint(admin.sm) != off
    r = await c.post("/api/fee-rules", json={"name": f"opz-{uuid.uuid4().hex[:6]}",
                                             "scope": "asset_class", "scope_ref": "us_option",
                                             "currency": "USD", "per_lot": "0.65"})
    assert r.status_code == 200, r.text

    # the chain, then the contract picked on it
    chain = (await c.get("/api/options/AAPL/chain?expiry=2027-01-15&right=call")).json()
    assert OCC in {row["call"]["symbol"] for row in chain["rows"]}
    async with admin.sm() as s, _fake_http() as http:
        await ensure_contract(s, await contracts_client(s, http), OCC)
        await s.commit()

    # preview and buy 2 contracts (qty 200, 480 $ of premium) at the ask: filled at once
    async with admin.sm() as s:
        pv = await preview_order(s, qs, _req(pid, OrderSide.buy, 200, "2.40"), now=NOW)
        assert pv.ok, pv
        o = await place_order(s, qs, _req(pid, OrderSide.buy, 200, "2.40"), now=NOW)
        await s.commit()
        assert o.status == OrderStatus.filled and o.avg_fill_price == D("2.40")
        fill = await s.scalar(select(Fill).where(Fill.order_id == o.id))
        assert (fill.fee_amount, fill.fee_currency) == (D("1.30"), "USD")  # 2 × 0.65
        v = await value_portfolio(s, qs, pid)
        [pos] = [p for p in v.positions if p.symbol == OCC]
        assert pos.qty == D(200) and pos.mark == D("2.35")  # the mid
        # owner 09/12: «Posizioni aperte» lists the real-money portfolios only; this
        # simulated one is read with the live (not archived) ones, as before that rule
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(open_view, "general_portfolio_ids", live_portfolio_ids)
            view = await open_positions(s, qs, NOW)
        [row] = [r for r in view["positions"] if r["symbol"] == OCC]
        assert row["option"]["contracts"] == 2

    # switched off: no open, a sell to close passes; the agents' catalog is today's
    await _switch(admin, False)
    assert await current_catalog_fingerprint(admin.sm) == off
    async with admin.sm() as s:
        with pytest.raises(SMTError) as refused:
            await place_order(s, qs, _req(pid, OrderSide.buy, 100, "2.40"), now=NOW)
        assert refused.value.code == ErrorCode.SYMBOL_NOT_ALLOWED  # «opzioni non attive»
        await s.rollback()
        o = await place_order(s, qs, _req(pid, OrderSide.sell, 100, "2.30", reduce_only=True),
                              now=NOW)
        await s.commit()
        assert o.status == OrderStatus.filled

    # on again: the last contract is closed the trading day before expiry
    await _switch(admin, True)
    qs.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"), ts=DAY_BEFORE)
    qs.set_quote(OCC, D("19.80"), D("20.20"), None, ts=DAY_BEFORE, provider="alpaca_options")
    async with admin.sm() as s:
        assert await expiry.close_before_expiry(s, qs, DAY_BEFORE) == 1
        await s.commit()
    async with admin.sm() as s:
        v = await value_portfolio(s, qs, pid)
        assert not [p for p in v.positions if p.symbol == OCC and p.qty != 0]
        ev = await s.scalar(select(OptionEvent).where(OptionEvent.portfolio_id == pid))
        assert (ev.kind, ev.contracts) == ("close_before", 1)
        texts = list(await s.scalars(select(TelegramOutbox.text)))
        assert any("in chiusura prima della scadenza" in t for t in texts), texts
        rows = [r for r in await trade_rows(s, qs) if r.portfolio_id == pid]
        assert rows and all(r.outcome != "open" for r in rows)
        assert any(r.exit_reason == "option_close_before" for r in rows)
