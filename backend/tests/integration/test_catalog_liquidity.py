"""«Catalogo più grande»: the monthly liquidity check of the catalog, against fake measures."""

from datetime import UTC, datetime

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.instruments import liquidity
from smtrading.instruments.liquidity import LiquidityJob, Measure, liquidity_check
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.marketdata import streaming

ROWS = [  # symbol, class, market, currency, source
    ("THIN", AssetClass.us_equity, "NYSE", "USD", InstrumentSource.catalog),
    ("CHEAP", AssetClass.us_equity, "NYSE", "USD", InstrumentSource.catalog),
    ("FAT", AssetClass.us_equity, "NASDAQ", "USD", InstrumentSource.catalog),
    ("HELD", AssetClass.us_equity, "NYSE", "USD", InstrumentSource.catalog),
    ("MINE", AssetClass.us_equity, "NYSE", "USD", InstrumentSource.manual),
    ("QUIET", AssetClass.us_equity, "NYSE", "USD", InstrumentSource.catalog),
    ("SMALL.ST", AssetClass.eu_equity, "STOCKHOLM", "SEK", InstrumentSource.catalog),
    ("BIG.AS", AssetClass.eu_equity, "EURONEXT_AMSTERDAM", "EUR", InstrumentSource.catalog),
    ("DUST-USD", AssetClass.crypto, "CRYPTO", "USD", InstrumentSource.catalog),
    ("EURCHF", AssetClass.forex, "FX", "CHF", InstrumentSource.catalog),
]


class FakeMeasures:
    def __init__(self):
        self.asked = []

    async def us(self, symbols):
        self.asked.append(("us", sorted(symbols)))
        return {"THIN": Measure(1_000_000, 50.0), "CHEAP": Measure(90_000_000, 1.2),
                "FAT": Measure(900_000_000, 120.0), "HELD": Measure(10.0, 1.0)}  # QUIET: no answer

    async def eu(self, instruments):
        self.asked.append(("eu", sorted(i.symbol for i in instruments)))
        return {"SMALL.ST": Measure(100_000), "BIG.AS": Measure(80_000_000)}

    async def crypto(self, instruments):
        self.asked.append(("crypto", sorted(i.symbol for i in instruments)))
        return {"DUST-USD": Measure(1_000)}


@pytest.fixture
async def env(fresh_db, redis_url):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await s.execute(text("UPDATE instruments SET active = false"))
        for sym, ac, market, ccy, source in ROWS:
            s.add(Instrument(symbol=sym, name=sym, asset_class=ac, market=market, currency=ccy, source=source))
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    await streaming.track(redis, ["HELD"], source="positions")  # in use: never deactivated
    yield sm, redis
    await redis.aclose()
    await engine.dispose()


async def _active(sm):
    async with sm() as s:
        return set(await s.scalars(select(Instrument.symbol).where(Instrument.active.is_(True))))


async def test_dry_run_then_apply(env):
    sm, redis = env
    fake = FakeMeasures()
    report = await liquidity_check(sm, redis, fake, apply=False)
    assert sorted(report.deactivated) == ["CHEAP", "DUST-USD", "SMALL.ST", "THIN"]
    assert report.protected == ["HELD"] and report.unmeasured == 1  # QUIET
    assert ("us", ["CHEAP", "FAT", "HELD", "QUIET", "THIN"]) in fake.asked  # MINE (manual), forex: not asked
    assert await _active(sm) == {s for s, *_ in ROWS}  # nothing changed without apply
    report = await liquidity_check(sm, redis, fake, apply=True)
    assert await _active(sm) == {"FAT", "HELD", "MINE", "QUIET", "BIG.AS", "EURCHF"}
    async with sm() as s:
        assert await s.scalar(select(Instrument.symbol).where(Instrument.symbol == "THIN")) == "THIN"  # kept


async def test_monthly_job_runs_once_on_the_first_saturday(env):
    sm, redis = env
    saturday = datetime(2026, 12, 5, 10, 30, tzinfo=liquidity.ROME).astimezone(UTC)
    assert liquidity.due_key(datetime(2026, 12, 5, 8, 0, tzinfo=UTC)) is None  # 09:00 in Rome: too early
    assert liquidity.due_key(datetime(2026, 12, 12, 10, 0, tzinfo=UTC)) is None  # the second Saturday
    assert liquidity.due_key(saturday) == "2026-12"
    fake = FakeMeasures()
    job = LiquidityJob(sm, redis, None, measures=fake, clock=lambda: saturday)
    report = await job.tick()
    assert report is not None and "THIN" in report.deactivated
    assert await job.tick() is None and len(fake.asked) == 3  # done for the month
    assert "THIN" in await redis.get(liquidity.STATE_KEY)


def test_thresholds_are_half_the_catalog_floors():
    us = Instrument(symbol="X", asset_class=AssetClass.us_equity)
    assert liquidity.too_thin(us, Measure(4_999_999, 10.0)) and not liquidity.too_thin(us, Measure(5e6, 10.0))
    assert liquidity.too_thin(us, Measure(5e7, 2.0))
    eu = Instrument(symbol="X.DE", asset_class=AssetClass.eu_equity)
    assert liquidity.too_thin(eu, Measure(499_999)) and not liquidity.too_thin(eu, Measure(500_000))
    fx = Instrument(symbol="EURUSD", asset_class=AssetClass.forex)
    assert not liquidity.too_thin(fx, Measure(0))


class EuDown(FakeMeasures):
    async def eu(self, instruments):
        from smtrading.marketsportal.yahoo import PortalYahooUnavailable
        raise PortalYahooUnavailable("yahoo quota near its limit (hour)")


async def test_a_class_that_cannot_be_measured_stays_unmeasured(env):
    # 05/12: Yahoo near its hourly limit failed the whole monthly check, every hour
    sm, redis = env
    report = await liquidity_check(sm, redis, EuDown(), apply=True)
    assert "THIN" in report.deactivated and "SMALL.ST" not in report.deactivated
    assert report.unmeasured == 3  # QUIET, SMALL.ST, BIG.AS
    assert {"SMALL.ST", "BIG.AS"} <= await _active(sm)
