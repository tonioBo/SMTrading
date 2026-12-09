"""The router's quote quality guard and provider quotas (plan 25), with fake providers."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from typing import ClassVar

import httpx
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector, ProviderPriority
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata import quality, quota, served
from smtrading.marketdata.cache import read_quote
from smtrading.marketdata.provider import DataProvider
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.router import MarketDataRouter
from smtrading.marketdata.types import Capability, Quote


class _P(DataProvider):
    """Answers `price` (a Decimal, an Exception to raise, or None for nothing)."""

    capabilities = frozenset({Capability.quote})
    asset_classes = frozenset({AssetClass.us_equity})
    price: ClassVar[object] = D(100)
    bid_ask: ClassVar[tuple | None] = None
    lag: ClassVar[timedelta] = timedelta(0)  # a delayed feed: its quotes' age
    calls: ClassVar[list] = []

    def _default_symbol(self, symbol, asset_class):
        return symbol

    async def get_quotes(self, items):
        type(self).calls.append([s for s, _ in items])
        p = type(self).price
        if isinstance(p, Exception):
            raise p
        if p is None:
            return {}
        bid, ask = type(self).bid_ask or (None, None)
        ts = datetime.now(UTC) - type(self).lag
        return {s: Quote(s, bid, ask, p, ts, self.name) for s, _ in items}


class QA(_P):
    name = "qa"


class QB(_P):
    name = "qb"


class QC(_P):
    name = "qc"


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    for cls in (QA, QB, QC):
        monkeypatch.setitem(PROVIDERS, cls.name, cls)
        monkeypatch.setattr(cls, "price", D(100))
        monkeypatch.setattr(cls, "bid_ask", None)
        monkeypatch.setattr(cls, "lag", timedelta(0))
        monkeypatch.setattr(cls, "calls", [])
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        (await s.get(Connector, "rssnews")).enabled = False
        s.add_all([
            *(Connector(name=n, enabled=True) for n in ("qa", "qb", "qc")),
            Instrument(symbol="NVDA", name="NVIDIA", asset_class=AssetClass.us_equity,
                       market="us", currency="USD"),
        ])
        await s.merge(ProviderPriority(asset_class=AssetClass.us_equity,
                                       capability=Capability.quote, providers=["qa", "qb", "qc"]))
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    async with httpx.AsyncClient() as http:
        yield MarketDataRouter(sm, redis, http), redis, sm
    await redis.aclose()
    await engine.dispose()


async def _quote(router) -> Quote:
    return (await router.get_quotes(["NVDA"], max_age_s=0))["NVDA"]


async def _events(redis) -> dict:
    return await quality.read_events(redis, datetime.now(UTC).timestamp())


async def test_ok_quote_is_accepted_and_remembered(env):
    router, redis, _ = env
    q = await _quote(router)
    assert q.provider == "qa" and q.suspect is None
    assert QB.calls == []
    ctx = (await router.guard.contexts(["NVDA"]))["NVDA"]
    assert ctx.ref.price == D(100) and [o.provider for o in ctx.others] == ["qa"]
    assert await _events(redis) == {}


async def test_wide_spread_is_counted_only(env):
    router, redis, _ = env
    QA.bid_ask = (D("145.6"), D("178.29"))
    QA.price = D("176.5")
    q = await _quote(router)
    assert q.suspect is None and QB.calls == []
    assert await _events(redis) == {("qa", "NVDA", "wide_spread"): 1}


async def test_jump_confirmed_by_the_next_provider_is_accepted(env):
    router, _redis, _ = env
    await _quote(router)
    QA.price = QB.price = D(130)
    q = await _quote(router)
    assert q.provider == "qa" and q.suspect is None and q.last == D(130)
    assert QB.calls == [["NVDA"]] and QC.calls == []
    assert (await router.guard.contexts(["NVDA"]))["NVDA"].ref.price == D(130)


async def test_jump_of_one_provider_replaced_by_the_consensus(env):
    router, redis, _ = env
    await _quote(router)
    QA.price, QB.price = D(150), D("100.4")
    q = await _quote(router)
    assert q.provider == "qb" and q.suspect is None and q.last == D("100.4")
    assert (await read_quote(redis, "NVDA")).provider == "qb"
    assert await _events(redis) == {("qa", "NVDA", "jump"): 1}


async def test_unconfirmed_jump_is_passed_on_suspect(env):
    router, redis, _ = env
    await _quote(router)
    QA.price = D(150)
    QB.price = RuntimeError("down")
    QC.price = None
    q = await _quote(router)
    assert q.provider == "qa" and q.suspect == "jump" and q.last == D(150)
    cached = await read_quote(redis, "NVDA")
    assert cached.suspect == "jump"
    now = datetime.now(UTC).timestamp()
    assert [s[1:] for s in await quality.read_suspects(redis, now)] == [("qa", "NVDA", "jump")]
    assert "NVDA" in await quality.suspect_since(redis, ["NVDA"])
    # the reference is not moved by a suspect quote; the next good one clears the run
    assert (await router.guard.contexts(["NVDA"]))["NVDA"].ref.price == D(100)
    QA.price = D("100.2")
    q = await _quote(router)
    assert q.suspect is None and (await read_quote(redis, "NVDA")).suspect is None
    assert await quality.suspect_since(redis, ["NVDA"]) == {}


async def test_lone_source_genuine_gap_is_accepted_in_bounded_time(env):
    """A real -20% gap with one answering source: suspect at first, accepted once it has
    held CONFIRM_JUMP_S (polls every 30 s), and the stops can act on it."""
    router, redis, _ = env
    now = [datetime.now(UTC).timestamp()]
    router.guard = quality.QuoteGuard(redis, clock=lambda: now[0])
    QB.price, QC.price = RuntimeError("down"), None
    await _quote(router)  # 100 accepted
    QA.price = D(80)
    seen = []
    for _ in range(6):
        now[0] += 30
        seen.append((await _quote(router)).suspect)
    assert seen[:3] == ["jump"] * 3  # 30, 60, 90 s after the gap
    first_ok = seen.index(None)
    assert 30 * (first_ok + 1) <= 30 + quality.CONFIRM_JUMP_S + 30  # bounded
    assert (await router.guard.contexts(["NVDA"]))["NVDA"].ref.price == D(80)
    assert await quality.suspect_since(redis, ["NVDA"]) == {}
    assert (await read_quote(redis, "NVDA")).suspect is None


async def test_lone_source_choppy_jump_accepted_when_the_reference_ages_out(env):
    """Quotes that flip around the reference never confirm each other; the new level is
    still accepted once the last accepted price is JUMP_WINDOW_S old."""
    router, redis, _ = env
    now = [datetime.now(UTC).timestamp()]
    router.guard = quality.QuoteGuard(redis, clock=lambda: now[0])
    QB.price, QC.price = RuntimeError("down"), None
    await _quote(router)  # 100 accepted at t0
    t0 = now[0]
    for i in range(int(quality.JUMP_WINDOW_S // 60)):
        now[0] = t0 + 60 * (i + 1) - 1
        QA.price = D(80) if i % 2 == 0 else D(130)
        assert (await _quote(router)).suspect == "jump"
    now[0] = t0 + quality.JUMP_WINDOW_S + 1
    QA.price = D(80)
    assert (await _quote(router)).suspect is None


async def test_disagreeing_providers_walk_to_a_third_for_consensus(env):
    router, _redis, _ = env
    await _quote(router)  # reference 100 from qa
    # qb answered 2 minutes ago at 100 (cached); qa now says 104: within the jump but not
    # with qb → disagree; qb (now 104.5) confirms qa
    await router.guard.accepted([Quote("NVDA", None, None, D(100), datetime.now(UTC), "qb")])
    QA.price, QB.price = D(104), D("104.5")
    q = await _quote(router)
    assert q.provider == "qa" and q.suspect is None and QB.calls == [["NVDA"]]


async def test_disagree_without_consensus_is_suspect(env):
    router, _redis, _ = env
    # each answer disagrees with another provider's recent price, and no two agree
    await router.guard.accepted([Quote("NVDA", None, None, D(100), datetime.now(UTC), p)
                                 for p in ("qb", "qc")])
    QA.price, QB.price, QC.price = D(104), D(108), D(112)
    q = await _quote(router)
    assert q.provider == "qa" and q.suspect == "disagree"
    assert QC.calls == [["NVDA"]]


async def test_stream_tick_check(env):
    router, _redis, _ = env
    await _quote(router)
    tick = Quote("NVDA", None, None, D(150), datetime.now(UTC), "qa")
    marked = await router.guard.check_stream(tick, AssetClass.us_equity)
    assert marked.suspect == "jump"
    ok = await router.guard.check_stream(
        Quote("NVDA", None, None, D(101), datetime.now(UTC), "qa"), AssetClass.us_equity)
    assert ok.suspect is None


# -- quotas -----------------------------------------------------------------------------

async def _set_budget(sm, name, **changes):
    async with sm() as s:
        await quota.save_override(s, name, changes)
        await s.commit()


async def test_every_admitted_call_is_counted(env):
    router, redis, _ = env
    for _ in range(3):
        await _quote(router)
    used = (await quota.usage(redis, ["qa", "qb"]))
    assert (used["qa"].minute, used["qa"].hour, used["qa"].day) == (3, 3, 3)
    assert used["qb"].day == 0


async def test_provider_near_its_daily_budget_is_demoted(env, monkeypatch):
    """The 90% rule alone: the day's pace (test_daily_budget_ahead_of_pace_goes_last) would
    demote a 10-call budget after 2 calls at midnight, after 6 at 10:00 UTC."""
    router, _redis, sm = env
    monkeypatch.setattr(quota, "ahead_of_pace", lambda *_a: False)
    await _set_budget(sm, "qa", per_day=10)
    for _ in range(8):
        await _quote(router)
    assert QB.calls == []
    await _quote(router)  # the 9th call: 90% used
    q = await _quote(router)
    assert q.provider == "qb"
    # still used when the others do not answer
    QB.price = QC.price = RuntimeError("down")
    assert (await _quote(router)).provider == "qa"


async def test_429_demotes_at_once_until_reset(env):
    router, redis, sm = env
    await _set_budget(sm, "qa", per_day=800)
    QA.price = RuntimeError("twelvedata: HTTP 429")
    q = await _quote(router)
    assert q.provider == "qb"
    QA.price = D(100)
    QA.calls.clear()
    assert (await _quote(router)).provider == "qb" and QA.calls == []
    used = (await quota.usage(redis, ["qa"]))["qa"]
    assert used.blocked_until == quota.next_reset(quota.DAY, datetime.now(UTC))
    await quota.unblock(redis, "qa")  # the reset (or the admin)
    assert (await _quote(router)).provider == "qa"


async def test_429_without_daily_budget_blocks_for_the_minute(env):
    router, redis, _ = env
    QA.price = RuntimeError("HTTP 429 Too Many Requests")
    await _quote(router)
    used = (await quota.usage(redis, ["qa"]))["qa"]
    assert used.blocked_until == quota.next_reset(quota.MINUTE, datetime.now(UTC)) \
        or (used.blocked_until - datetime.now(UTC)).total_seconds() <= 61


async def test_only_provider_without_daily_budget_is_never_skipped(env):
    router, redis, sm = env
    async with sm() as s:
        row = await s.get(ProviderPriority, (AssetClass.us_equity, Capability.quote))
        row.providers = ["qa"]
        await s.commit()
    await quota.block(redis, "qa", quota.Budget(60, None, None))
    assert (await _quote(router)).provider == "qa"


async def test_daily_429_provider_is_not_called_at_all(env):
    """Twelve Data out of credits for the day: no more calls (each would be refused and
    counted) while the others keep serving, nor when they all fail."""
    router, redis, sm = env
    await _set_budget(sm, "qa", per_day=800)
    QA.price = RuntimeError("twelvedata: HTTP 429: You have run out of API credits for the day")
    assert (await _quote(router)).provider == "qb"
    QA.calls.clear()
    QB.price = QC.price = None  # nothing from the others
    from smtrading.common.errors import SMTError
    with pytest.raises(SMTError) as ei:
        await _quote(router)
    assert QA.calls == []
    assert "quota exhausted (429)" in ei.value.details["errors"]["qa"]
    now = datetime.now(UTC)  # the connectors' calls are counted per minute (flow.pulses)
    rows = await served.read(redis, now - timedelta(minutes=2), now + timedelta(minutes=2), 100)
    assert sum(r.n for r in rows if r.connector == "qa" and r.outcome == served.ERROR) == 1


async def test_daily_budget_used_up_is_skipped_even_when_alone(env):
    router, redis, sm = env
    async with sm() as s:
        row = await s.get(ProviderPriority, (AssetClass.us_equity, Capability.quote))
        row.providers = ["qa"]
        await s.commit()
    await _set_budget(sm, "qa", per_day=5)
    await quota.count(redis, "qa", 5)
    from smtrading.common.errors import SMTError
    with pytest.raises(SMTError):
        await _quote(router)
    assert QA.calls == []


async def test_daily_budget_ahead_of_pace_goes_last(env):
    router, redis, sm = env
    await _set_budget(sm, "qa", per_day=1000)
    await quota.count(redis, "qa", 999)  # far ahead of any hour's pace, not used up
    assert (await _quote(router)).provider == "qb"
    QB.price = QC.price = RuntimeError("down")
    assert (await _quote(router)).provider == "qa"  # still the last resort


async def test_a_delayed_answer_confirms_a_newer_cached_quote(env):
    """08/12/2026: a newer quote from a real-time fallback in the cache and the first
    provider 15 min delayed: its answer could not replace the cached quote, fetched_at never
    moved and every reader asked the provider again (EUNL.DE: Yahoo every second from the
    engine's sweep). The answer now dates the cached quote: the next read within max_age_s
    is a cache hit."""
    from smtrading.marketdata.cache import write_quote

    router, redis, _ = env
    now = datetime.now(UTC)
    fallback = Quote("NVDA", None, None, D(101), now - timedelta(minutes=1), "qb")
    await write_quote(redis, fallback, fetched_at=now - timedelta(minutes=1))
    QA.lag = timedelta(minutes=15)
    await router.get_quotes(["NVDA"], max_age_s=5)
    assert len(QA.calls) == 1
    again = (await router.get_quotes(["NVDA"], max_age_s=5))["NVDA"]
    assert len(QA.calls) == 1  # a cache hit: the newer quote, still the latest known
    assert again.provider == "qb" and again.last == D(101)


@pytest.fixture
def market_open(monkeypatch):
    """The instruments' market open (True) or closed (False), whatever the clock says."""
    from types import SimpleNamespace

    from smtrading.marketdata import router as router_mod

    state = {"open": True}
    monkeypatch.setattr(router_mod, "market_status",
                        lambda market, at: SimpleNamespace(is_open=state["open"]))
    return state


async def test_an_outdated_answer_falls_through_to_a_fresher_provider(env, market_open):
    """09/12/2026 ERG.MI: eToro, first for Milan, answered a rate frozen since 06/11 and the
    walk stopped there: Yahoo's current price was never asked. A quote older than the
    class's «quota vecchia» threshold while the market is open lets the next providers
    answer; the freshest is kept."""
    router, redis, _ = env
    QA.lag, QA.price = timedelta(days=33), D("94.8")
    q = await _quote(router)
    assert q.provider == "qb" and q.suspect is None and q.last == D(100)
    assert (await read_quote(redis, "NVDA")).provider == "qb"
    others = (await router.guard.contexts(["NVDA"]))["NVDA"].others
    assert [o.provider for o in others] == ["qb"]  # the frozen rate is not remembered
    assert QB.calls == [["NVDA"]] and QC.calls == []


async def test_the_freshest_of_outdated_answers_is_kept(env, market_open):
    router, _redis, _ = env
    QA.lag = timedelta(days=33)
    QB.lag, QB.price = timedelta(minutes=40), D(101)
    QC.lag, QC.price = timedelta(minutes=10), D("100.5")
    q = await _quote(router)
    assert q.provider == "qc" and q.suspect is None
    QB.price = QC.price = None
    q = await _quote(router)  # no fresher source: the outdated answer, as before
    assert q.provider == "qa" and q.suspect is None


async def test_an_old_answer_ends_the_walk_when_the_market_is_closed(env, market_open):
    router, _redis, _ = env
    market_open["open"] = False
    QA.lag = timedelta(days=3)  # the last close, over a weekend
    q = await _quote(router)
    assert q.provider == "qa" and QB.calls == []


async def test_a_frozen_price_does_not_make_the_market_price_suspect(env, market_open):
    """The frozen rate accepted when no other source answered must not mark the next
    source's current price `disagree` (ERG.MI: Yahoo suspect from 10:16 to the evening)."""
    router, _redis, _ = env
    QA.lag, QA.price = timedelta(days=33), D("94.8")
    QB.price = QC.price = None
    assert (await _quote(router)).provider == "qa"
    QA.price, QB.price = None, D(100)
    q = await _quote(router)
    assert q.provider == "qb" and q.suspect is None
