"""«Storico dei prezzi», 08/12/2026: the daily series held by Alpaca and stored while its bars were raw (a split: a
fake jump) are taken again split-adjusted, by the operator's command (`storico.adjust`), against a fake router."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.router import HistoryAnswer
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.storico import adjust, backfill, context, store
from smtrading.storico.models import PriceBackfill

D = Decimal
NOW = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
SPLIT = datetime(2024, 6, 10, tzinfo=UTC)  # a 4:1 split
FIRST = datetime(2016, 1, 4, 5, tzinfo=UTC)


def weekdays(first, close, volume=lambda ts: 5):
    out, d = [], first
    while d < NOW.replace(hour=0):
        if d.weekday() < 5:
            c = D(str(close(d)))
            out.append(Bar(d, c, c, c, c, D(str(volume(d)))))
        d += timedelta(days=1)
    return out


def raw(ts):  # Alpaca before 08/12: raw closes, 400 before the split and 100 after
    return 400 if ts < SPLIT else 100


def adjusted(ts):  # Alpaca with adjustment=split (and Yahoo): 100 throughout
    return 100


def raw_volume(ts):
    return 5 if ts < SPLIT else 20


def adjusted_volume(ts):
    return 20


class Router:
    """`series[name]`: each provider's daily bars; `only` honoured; `calls`: (provider, symbol)."""

    def __init__(self, series, refuse_feed=False):
        self.series, self.calls, self.refuse_feed = series, [], refuse_feed

    async def history_bars(self, symbol, tf, start, end, *, allow=None, only=None):
        assert tf == Timeframe.d1
        if self.refuse_feed:
            context.current().feed_refused = "sip 403: subscription does not permit"
        for name, by_symbol in self.series.items():
            if only is not None and name != only:
                continue
            self.calls.append((name, symbol))
            got = [b for b in by_symbol.get(symbol, []) if start <= b.ts < end]
            first = min((b.ts for b in got), default=end)
            return HistoryAnswer(symbol, got, name, first <= start + timedelta(days=5), first)
        return HistoryAnswer(symbol, None, None, False, end, unsupported=True)


@pytest.fixture
async def env(fresh_db, redis_url):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await s.execute(text("UPDATE instruments SET active = false"))
        for sym in ("AAPL", "MSFT", "NVDA"):
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ",
                             currency="USD"))
        s.add(Instrument(symbol="BTC-USD", name="BTC", asset_class=AssetClass.crypto, market="CRYPTO",
                         currency="USD"))
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    async with sm() as s:
        await backfill.seed(s, NOW)
        await s.commit()
    yield sm, redis
    await redis.aclose()
    await engine.dispose()


async def _store(sm, symbol, parts):
    async with sm() as s:
        for provider, bars in parts:
            await store.write_bars(s, "1d", store.bar_rows(symbol, provider, bars))
        first = min(b.ts for _, bars in parts for b in bars)
        await s.execute(text("UPDATE price_backfill SET status = 'done', provider = :p, cursor_ts = :c, bars = 1 "
                             "WHERE symbol = :s AND kind = '1d'"), {"p": parts[0][0], "c": first, "s": symbol})
        await s.commit()


async def _series(sm, symbol):
    async with sm() as s:
        return (await s.execute(text("SELECT day, close, volume, provider FROM bars_1d WHERE symbol = :s "
                                     "ORDER BY day"), {"s": symbol})).all()


def _jumps(rows):
    return [(a.day, b.day) for a, b in pairwise(rows) if abs(b.close / a.close - 1) > D("0.2")]


async def _confirm(sm, days):
    async with sm() as s:
        await s.execute(text("DELETE FROM storico_sends"))
        for d in days:
            await s.execute(text("INSERT INTO storico_sends (tipo, giorno, status) VALUES ('1d', :d, 'confirmed')"),
                            {"d": d})
        await s.commit()


async def _sends(sm):
    async with sm() as s:
        return dict((await s.execute(text("SELECT giorno, status FROM storico_sends"))).all())


PRE, POST = date(2020, 6, 1), date(2025, 6, 2)  # a day before the split, one after


@pytest.fixture
async def legacy(env):
    """AAPL: Alpaca's raw series (the split as a jump); MSFT: Yahoo's (split-adjusted); NVDA: Alpaca's, no split;
    BTC-USD: Alpaca's crypto series with a crash. Alpaca now answers split-adjusted."""
    sm, redis = env
    await _store(sm, "AAPL", [("alpaca", weekdays(FIRST, raw, raw_volume))])
    await _store(sm, "MSFT", [("yahoo", weekdays(FIRST, raw))])  # a jump, but Yahoo's: never touched
    await _store(sm, "NVDA", [("alpaca", weekdays(FIRST, adjusted, adjusted_volume))])
    await _store(sm, "BTC-USD", [("alpaca", weekdays(FIRST, raw))])
    await _confirm(sm, [PRE, POST])
    router = Router({"alpaca": {s: weekdays(FIRST, adjusted, adjusted_volume) for s in ("AAPL", "MSFT", "NVDA",
                                                                                          "BTC-USD")},
                     "yahoo": {"MSFT": weekdays(FIRST, adjusted)}})
    return sm, redis, router


async def test_dry_run_lists_the_raw_series_and_the_days_that_would_change(legacy):
    sm, redis, router = legacy
    before = {s: await _series(sm, s) for s in ("AAPL", "MSFT", "NVDA", "BTC-USD")}
    report = await adjust.split_adjust(sm, router, NOW, redis=redis)
    assert [c for c in router.calls] == [("alpaca", "AAPL")]  # only Alpaca's stock series with a jump
    [plan] = report.plans
    pre_split = sum(1 for b in weekdays(FIRST, raw) if b.ts < SPLIT)
    assert (plan.symbol, plan.outcome, len(plan.changed)) == ("AAPL", adjust.TO_FIX, pre_split)
    assert (plan.jumps_before, plan.jumps_after) == (1, 0)
    assert report.summary()["giorni_da_rimandare"] == pre_split
    assert {s: await _series(sm, s) for s in before} == before  # nothing written
    assert await _sends(sm) == {PRE: "confirmed", POST: "confirmed"}


async def test_apply_replaces_the_raw_series_marks_only_changed_days_and_is_idempotent(legacy):
    sm, redis, router = legacy
    msft = await _series(sm, "MSFT")
    report = await adjust.split_adjust(sm, router, NOW, apply=True, redis=redis)
    assert [p.outcome for p in report.plans] == [adjust.FIXED]
    rows = await _series(sm, "AAPL")
    assert _jumps(rows) == [] and {r.close for r in rows} == {D(100)} and {r.provider for r in rows} == {"alpaca"}
    assert {r.volume for r in rows} == {D(20)}  # split-adjusted volumes too
    assert len(rows) == len(weekdays(FIRST, raw))
    assert await _series(sm, "MSFT") == msft  # Yahoo's series untouched
    assert await _sends(sm) == {PRE: "stale", POST: "confirmed"}  # only the days that changed
    async with sm() as s:
        row = await s.get(PriceBackfill, ("AAPL", "1d"))
        assert row.status == "done" and row.provider == "alpaca"
        assert await store.covered_until(s, "AAPL", "1d", FIRST) is not None

    # again: no jump left, nothing asked; every Alpaca series asked: nothing changes, nothing sent again
    await _confirm(sm, [PRE, POST])
    router.calls.clear()
    assert (await adjust.split_adjust(sm, router, NOW, apply=True, redis=redis)).plans == []
    assert router.calls == []
    report = await adjust.split_adjust(sm, router, NOW, apply=True, every=True, redis=redis)
    assert sorted(router.calls) == [("alpaca", "AAPL"), ("alpaca", "NVDA")]  # no crypto, no Yahoo series
    assert {p.outcome for p in report.plans} == {adjust.SAME}
    assert await _series(sm, "AAPL") == rows
    assert await _sends(sm) == {PRE: "confirmed", POST: "confirmed"}


async def test_a_series_held_by_yahoo_is_never_asked_even_when_named(legacy):
    sm, redis, router = legacy
    async with sm() as s:  # a seam: Yahoo's bars joined to Alpaca's
        await store.write_bars(s, "1d", store.bar_rows("MSFT", "alpaca", [weekdays(FIRST, raw)[0]]))
        await s.commit()
    msft = await _series(sm, "MSFT")
    report = await adjust.split_adjust(sm, router, NOW, apply=True, symbols=["MSFT", "BTC-USD"], redis=redis)
    assert router.calls == []
    assert [(p.symbol, p.outcome) for p in report.plans] == [("BTC-USD", adjust.CRYPTO),
                                                             ("MSFT", adjust.NOT_ALPACA)]
    assert await _series(sm, "MSFT") == msft


async def test_a_refetch_the_guards_refuse_replaces_nothing(legacy):
    sm, redis, router = legacy
    before = await _series(sm, "AAPL")
    hole = NOW.replace(hour=0) - timedelta(days=60)
    router.series["alpaca"]["AAPL"] = [b for b in weekdays(FIRST, adjusted, adjusted_volume)
                                       if not hole <= b.ts < hole + timedelta(days=3)]
    report = await adjust.split_adjust(sm, router, NOW, apply=True, redis=redis)
    [plan] = report.plans
    assert plan.outcome == adjust.REFUSED and plan.reason == "giorni recenti mancanti"
    assert await _series(sm, "AAPL") == before
    assert await _sends(sm) == {PRE: "confirmed", POST: "confirmed"}


async def test_a_refused_feed_stops_the_repair(legacy):
    """The stored series are SIP's: IEX bars (history from 2020, other volumes) are never compared with them."""
    sm, redis, router = legacy
    router.refuse_feed = True
    before = await _series(sm, "AAPL")
    report = await adjust.split_adjust(sm, router, NOW, apply=True, redis=redis)
    assert report.stopped and "sip" in report.stopped
    assert [p.outcome for p in report.plans] == [adjust.NOT_ASKED]
    assert await _series(sm, "AAPL") == before


async def test_a_pending_row_is_left_to_the_backfill(legacy):
    sm, redis, router = legacy
    async with sm() as s:
        await s.execute(text("UPDATE price_backfill SET status = 'pending' WHERE symbol = 'AAPL' AND kind = '1d'"))
        await s.commit()
    report = await adjust.split_adjust(sm, router, NOW, apply=True, redis=redis)
    assert router.calls == [] and [p.outcome for p in report.plans] == [adjust.BUSY]
    async with sm() as s:
        assert (await s.scalars(select(PriceBackfill.status).where(PriceBackfill.symbol == "AAPL",
                                                                   PriceBackfill.kind == "1d"))).one() == "pending"


async def test_the_command_is_a_dry_run_unless_apply(legacy):
    import json

    from smtrading.cli import build_parser, run_storico_split_adjust

    sm, redis, router = legacy
    before = await _series(sm, "AAPL")
    args = build_parser().parse_args(["storico-split-adjust"])
    code, out = await run_storico_split_adjust(args, sm, router, redis, now=NOW)
    first, summary = (json.loads(line) for line in out.splitlines())
    assert code == 0 and first["simbolo"] == "AAPL" and first["esito"] == adjust.TO_FIX
    assert first["primo_cambiato"] == FIRST.date().isoformat() and first["salti_prima"] == 1
    assert summary["riepilogo"]["modo"].startswith("prova") and summary["riepilogo"]["esiti"] == {adjust.TO_FIX: 1}
    assert await _series(sm, "AAPL") == before
    args = build_parser().parse_args(["storico-split-adjust", "--apply", "--symbol", "aapl"])
    code, out = await run_storico_split_adjust(args, sm, router, redis, now=NOW)
    assert code == 0 and json.loads(out.splitlines()[0])["esito"] == adjust.FIXED
    assert _jumps(await _series(sm, "AAPL")) == []


async def test_not_right_after_utc_midnight(legacy):
    """The series ends at today's UTC midnight: within END_LAG of it Alpaca would answer from IEX, not SIP."""
    sm, redis, router = legacy
    report = await adjust.split_adjust(sm, router, NOW.replace(hour=0, minute=5), apply=True, redis=redis)
    assert report.stopped and report.plans == [] and router.calls == []
