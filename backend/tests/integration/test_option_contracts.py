"""Option contracts created on demand from Alpaca's contract (spec opzioni §3); Alpaca
faked with httpx.MockTransport."""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.options import switch
from smtrading.options.contracts import AlpacaContractsClient, ensure_contract, refresh_contracts
from smtrading.options.models import OptionContract
from smtrading.seed import run_seed

D = Decimal
SYM = "AAPL270115C00200000"


def contract_json(symbol=SYM, *, underlying="AAPL", expiry="2027-01-15", deliver=100,
                  multiplier="100", tradable=True, oi="1234"):
    return {
        "id": "c0ffee00-0000-4000-8000-000000000001", "symbol": symbol,
        "name": "AAPL Jan 15 2027 200 Call", "status": "active", "tradable": tradable,
        "expiration_date": expiry, "root_symbol": symbol[:4], "underlying_symbol": underlying,
        "type": "call", "style": "american", "strike_price": "200", "multiplier": multiplier,
        "size": "100", "open_interest": oi, "open_interest_date": "2026-12-07",
        "close_price": "12.5", "ppind": True,
        "deliverables": [{"type": "equity", "symbol": underlying, "amount": str(deliver),
                          "allocation_percentage": "100", "settlement_type": "T+1"}],
    }


class FakeAlpaca:
    def __init__(self, contracts: dict):
        self.contracts, self.calls = contracts, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(str(request.url))
        assert request.headers["APCA-API-KEY-ID"] == "KEY"
        sym = request.url.path.rsplit("/", 1)[-1]
        if sym in self.contracts:
            return httpx.Response(200, json=self.contracts[sym])
        return httpx.Response(404, json={"message": "not found"})

    def client(self) -> AlpacaContractsClient:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return AlpacaContractsClient(http, key_id="KEY", secret_key="SECRET")


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def on(db_session):
    await run_seed(db_session)
    await switch.set_options_switch(db_session, on=True, actor="test")


async def test_ensure_creates_instrument_and_contract(db_session, on):
    fake = FakeAlpaca({SYM: contract_json()})
    inst = await ensure_contract(db_session, fake.client(), SYM)
    assert inst.asset_class == AssetClass.us_option and inst.lot_size == 100
    assert inst.currency == "USD" and inst.shortable is False and inst.active
    aapl = await db_session.get(Instrument, "AAPL")
    assert inst.market == aapl.market and inst.name == "AAPL call 200 · 15/01/2027"
    c = await db_session.get(OptionContract, SYM)
    assert c.underlying == "AAPL" and c.right == "call" and c.strike == D(200)
    assert c.expiry == date(2027, 1, 15) and c.standard and c.penny and c.tradable
    assert c.open_interest == 1234 and c.multiplier == 100 and c.style == "american"
    assert fake.calls and "/v2/options/contracts/" + SYM in fake.calls[0]


async def test_ensure_is_idempotent(db_session, on):
    fake = FakeAlpaca({SYM: contract_json()})
    a = await ensure_contract(db_session, fake.client(), SYM)
    b = await ensure_contract(db_session, fake.client(), SYM)
    assert a.symbol == b.symbol and len(fake.calls) == 1
    n = await db_session.scalar(select(func.count()).select_from(OptionContract)
                                .where(OptionContract.symbol == SYM))
    assert n == 1


async def test_ensure_refused_when_off_makes_no_call(db_session):
    await run_seed(db_session)
    fake = FakeAlpaca({SYM: contract_json()})
    with pytest.raises(SMTError) as e:
        await ensure_contract(db_session, fake.client(), SYM)
    assert e.value.code == ErrorCode.OPTIONS_DISABLED and fake.calls == []
    assert await db_session.get(Instrument, SYM) is None


async def test_unknown_or_non_us_underlying_refused(db_session, on):
    fake = FakeAlpaca({SYM: contract_json(underlying="ZZZZQ"),
                       "ENI270115C00010000": contract_json("ENI270115C00010000",
                                                          underlying="ENI.MI")})
    for sym in (SYM, "ENI270115C00010000"):
        with pytest.raises(SMTError):
            await ensure_contract(db_session, fake.client(), sym)
        assert await db_session.get(Instrument, sym) is None
    with pytest.raises(SMTError) as e:  # Alpaca does not know it
        await ensure_contract(db_session, fake.client(), "AAPL270115C00999000")
    assert e.value.code == ErrorCode.SYMBOL_NOT_FOUND


async def test_adjusted_contract_marked_not_standard(db_session, on):
    adj = "AAPL1270115C00200000"
    fake = FakeAlpaca({adj: contract_json(adj, deliver=150)})
    await ensure_contract(db_session, fake.client(), adj)
    assert (await db_session.get(OptionContract, adj)).standard is False
    m = "AAPL270115C00210000"
    fake.contracts[m] = contract_json(m, multiplier="150")
    await ensure_contract(db_session, fake.client(), m)
    assert (await db_session.get(OptionContract, m)).standard is False


async def test_expired_contract_deactivated(db_session, on):
    fake = FakeAlpaca({SYM: contract_json(oi="10")})
    await ensure_contract(db_session, fake.client(), SYM)
    fake.contracts[SYM] = contract_json(oi="99", tradable=False)
    await refresh_contracts(db_session, fake.client(), [SYM], today=date(2026, 12, 9))
    c = await db_session.get(OptionContract, SYM)
    assert c.open_interest == 99 and c.tradable is False
    assert (await db_session.get(Instrument, SYM)).active
    calls = len(fake.calls)
    await refresh_contracts(db_session, fake.client(), [SYM], today=date(2027, 1, 16))
    assert (await db_session.get(Instrument, SYM)).active is False
    assert len(fake.calls) == calls  # an expired contract is not read again


async def test_0071_round_trip(fresh_db):
    import asyncio

    from sqlalchemy import text
    from test_options_switches_db import _alembic

    from smtrading.common.db import make_engine

    await asyncio.to_thread(_alembic, fresh_db, "downgrade", "0070")
    engine = make_engine(fresh_db)
    async with engine.connect() as conn:
        assert await conn.scalar(text("select to_regclass('option_contracts')")) is None
    await asyncio.to_thread(_alembic, fresh_db, "upgrade", "head")
    async with engine.connect() as conn:
        assert await conn.scalar(text("select to_regclass('option_events')")) is not None
    await engine.dispose()
