"""The nightly snapshot's database side (`lab.snapshot.DbStore`, later the Sestante step): which stocks, resume, done."""

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.lab import snapshot
from smtrading.lab.snapshot_models import FundamentalsSnapshot
from smtrading.marketdata.types import Fundamentals

DAY = date(2026, 12, 8)


def _instr(sym, cls, market, *, active=True, sector=None):
    return Instrument(symbol=sym, name=sym, asset_class=cls, market=market, currency="USD", active=active,
                      sector=sector)


async def test_store_stocks_resume_and_done(fresh_db):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sm() as s, s.begin():
            s.add_all([
                _instr("ZZUS", AssetClass.us_equity, "NYSE", sector="Tecnologia"),
                _instr("ZZEU", AssetClass.eu_equity, "XETRA"),
                _instr("ZZETF", AssetClass.us_equity, "NYSE", sector="ETF"),
                _instr("ZZOLD", AssetClass.us_equity, "NASDAQ", active=False),
                _instr("ZZBTC-USD", AssetClass.crypto, "CRYPTO"),
            ])
        store = snapshot.DbStore(sm)
        stocks = [s for s in await store.stocks(["us_equity", "eu_equity"]) if s.startswith("ZZ")]
        assert stocks == ["ZZEU", "ZZUS"]

        f = Fundamentals("ZZUS", None, None, None, Decimal(10), Decimal(5), None, None, None, None, "USD",
                         {"beta": Decimal("1.5")})
        at = datetime(2026, 12, 8, 22, 50, tzinfo=UTC)
        await store.write_fundamentals(snapshot.fundamentals_row(DAY, f, at))
        await store.write_fundamentals(snapshot.fundamentals_row(DAY, f, at))  # written again: one row
        assert await store.fundamentals_done(DAY) == {"ZZUS"}
        async with sm() as s:
            row = await s.get(FundamentalsSnapshot, (DAY, "ZZUS"))
        assert row.collected_at == at and row.provider == "router" and row.extra == {"beta": "1.5"}

        key = f"{DAY.isoformat()}:fondamentali"
        assert not await store.is_done(key)
        await store.mark_done(key)
        await store.mark_done(key)
        assert await store.is_done(key)
    finally:
        await engine.dispose()
