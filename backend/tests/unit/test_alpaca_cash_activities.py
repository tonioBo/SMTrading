"""Alpaca cash activities (CSD, CSW, JNLC, INT, DIV...): read by `cash_activities`, the
shape of GET /v2/account/activities (docs.alpaca.markets/docs/account-activities)."""

from datetime import date
from decimal import Decimal

import httpx

from smtrading.brokers.alpaca_core import CASH_ACTIVITY_TYPES
from smtrading.brokers.alpaca_paper import AlpacaPaperAdapter
from smtrading.brokers.base import BrokerAdapter
from smtrading.brokers.live.fake import FakeLiveBroker

D = Decimal
CFG = {"key_id": "KID", "secret_key": "SEC"}


def _adapter(fake: FakeLiveBroker, seen: list | None = None) -> AlpacaPaperAdapter:
    transport = fake.transport()

    async def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return await transport.handle_async_request(request)

    return AlpacaPaperAdapter(CFG, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_types_cover_capital_and_income():
    for t in ("CSD", "CSW", "JNLC", "ACATC", "INT", "INTNRA", "INTTW", "DIV", "DIVNRA",
              "DIVFEE", "CGD"):
        assert t in CASH_ACTIVITY_TYPES
    assert "FEE" not in CASH_ACTIVITY_TYPES and "CFEE" not in CASH_ACTIVITY_TYPES


async def test_reads_cash_activities_signed():
    fake = FakeLiveBroker()
    a = fake.alpaca_cash_activity("CSD", D("500"), "2026-12-01")
    b = fake.alpaca_cash_activity("CSW", D("-200"), "2026-12-02")
    c = fake.alpaca_cash_activity("DIV", D("3.10"), "2026-12-03", symbol="MSFT")
    assert fake.alpaca.cash == D("1303.10")
    seen: list[httpx.Request] = []
    out = await _adapter(fake, seen).cash_activities(date(2026, 11, 30))
    assert [x.id for x in out] == [a, b, c]
    assert [(x.kind, x.amount, x.currency) for x in out] == [
        ("CSD", D("500"), "USD"), ("CSW", D("-200"), "USD"), ("DIV", D("3.10"), "USD")]
    assert out[2].symbol == "MSFT" and out[0].day == date(2026, 12, 1)
    assert seen[0].url.path == "/v2/account/activities"
    assert seen[0].url.params["activity_types"] == ",".join(CASH_ACTIVITY_TYPES)
    assert {r.method for r in seen} == {"GET"}


async def test_since_and_paging(monkeypatch):
    import smtrading.brokers.alpaca_core as core

    monkeypatch.setattr(core, "_ACTIVITIES_PAGE", 2)
    fake = FakeLiveBroker()
    fake.alpaca_cash_activity("INT", D("1"), "2026-11-01")
    ids = [fake.alpaca_cash_activity("INT", D(n), f"2026-12-0{n}") for n in range(1, 6)]
    out = await _adapter(fake).cash_activities(date(2026, 12, 1))
    assert [x.id for x in out] == ids


async def test_bad_rows_skipped():
    fake = FakeLiveBroker()
    fake.alpaca_activities.append({"activity_type": "CSD", "date": "2026-12-01",
                                   "net_amount": "5"})  # no id
    fake.alpaca_activities.append({"id": "x::1", "activity_type": "CSD",
                                   "date": "2026-12-01"})  # no amount
    fake.alpaca_activities.append({"id": "x::2", "activity_type": "CSD",
                                   "date": "nope", "net_amount": "5"})
    ok = fake.alpaca_cash_activity("CSD", D("7"), "2026-12-01")
    out = await _adapter(fake).cash_activities(date(2026, 11, 1))
    assert [x.id for x in out] == [ok]


async def test_default_adapter_lists_none():
    assert await BrokerAdapter.cash_activities(object(), date(2026, 1, 1)) is None
