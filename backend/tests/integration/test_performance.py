from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.performance.service import get_performance, return_pcts
from smtrading.risk.models import EquitySnapshot, SnapshotKind

D = Decimal
NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


async def _snap(session, portfolio_id, ts, equity, *, day_open=False):
    session.add(EquitySnapshot(
        portfolio_id=portfolio_id, ts=ts,
        kind=SnapshotKind.day_open if day_open else SnapshotKind.periodic,
        local_date=ts.date() if day_open else None,
        equity_eur=D(equity), cash_eur=D(equity), exposure_eur=D(0), margin_used_eur=D(0),
    ))
    await session.flush()


@pytest.fixture
async def series(db_session, portfolio):
    pid = portfolio.id
    await _snap(db_session, pid, NOW - timedelta(days=40), "50", day_open=True)  # outside 1m
    await _snap(db_session, pid, NOW - timedelta(days=3), "100", day_open=True)
    await _snap(db_session, pid, NOW - timedelta(days=3) + timedelta(hours=4), "105")
    await _snap(db_session, pid, NOW - timedelta(days=2), "102", day_open=True)
    await _snap(db_session, pid, NOW - timedelta(days=2) + timedelta(hours=4), "99.75")
    await _snap(db_session, pid, NOW - timedelta(days=1), "106.08", day_open=True)
    await _snap(db_session, pid, NOW - timedelta(hours=2), "110")
    return pid


async def test_return_drawdown_and_sharpe(db_session, series):
    perf = await get_performance(db_session, series, "1m", now=NOW)
    # 1m and longer: the series has the day_open points only ...
    assert [p["equity_eur"] for p in perf["series"]] == [D("100.00"), D("102.00"), D("106.08")]
    assert perf["series"][0]["ts"] == NOW - timedelta(days=3)
    # ... but the statistics use every snapshot of the period
    assert perf["return_pct"] == D("10.0000")
    assert perf["max_drawdown_pct"] == D("-5.0000")  # 105 -> 99.75
    # day_open returns +2%, +4%: mean 3%, sample stdev 1.41421%, x sqrt(252) = 3*sqrt(126)
    assert perf["sharpe"] == D("33.6749")


async def test_periods_filter_the_series(db_session, series):
    everything = await get_performance(db_session, series, "all", now=NOW)
    assert len(everything["series"]) == 4  # day_open points
    assert everything["return_pct"] == D("120.0000")  # 50 -> 110
    assert everything["max_drawdown_pct"] == D("-5.0000")

    day = await get_performance(db_session, series, "1d", now=NOW)
    assert [p["equity_eur"] for p in day["series"]] == [D("106.08"), D("110.00")]
    assert day["return_pct"] == D("3.6953")  # 110/106.08 - 1
    assert day["max_drawdown_pct"] == D("0.0000")
    assert day["sharpe"] is None  # one day_open point


async def test_empty_and_single_point(db_session, portfolio):
    perf = await get_performance(db_session, portfolio.id, "1w", now=NOW)
    assert perf == {"series": [], "return_pct": None, "max_drawdown_pct": None, "sharpe": None}

    await _snap(db_session, portfolio.id, NOW - timedelta(hours=1), "100")
    perf = await get_performance(db_session, portfolio.id, "1w", now=NOW)
    assert perf["return_pct"] == D("0.0000")
    assert perf["max_drawdown_pct"] == D("0.0000")
    assert perf["sharpe"] is None


async def test_flat_day_opens_have_no_sharpe(db_session, portfolio):
    for i in range(3):
        await _snap(db_session, portfolio.id, NOW - timedelta(days=3 - i), "100", day_open=True)
    perf = await get_performance(db_session, portfolio.id, "1w", now=NOW)
    assert perf["sharpe"] is None  # zero standard deviation


async def test_invalid_period(db_session, portfolio):
    with pytest.raises(SMTError) as exc:
        await get_performance(db_session, portfolio.id, "2y", now=NOW)  # type: ignore[arg-type]
    assert exc.value.code == ErrorCode.INVALID_ORDER
    assert exc.value.details["field"] == "period"


def test_downsample_keeps_last_of_each_bucket():
    from smtrading.performance.service import downsample

    assert downsample([1, 2, 3], 5) == [1, 2, 3]
    assert downsample(list(range(10)), 5) == [1, 3, 5, 7, 9]
    assert downsample(list(range(11)), 5) == [2, 5, 8, 10]
    out = downsample(list(range(1201)), 500)
    assert len(out) <= 500 and out[-1] == 1200


async def test_intraday_series_is_capped(db_session, portfolio):
    from smtrading.performance.service import MAX_SERIES_POINTS

    start = NOW - timedelta(hours=20)
    for i in range(1200):  # one periodic snapshot a minute
        db_session.add(EquitySnapshot(
            portfolio_id=portfolio.id, ts=start + timedelta(minutes=i),
            kind=SnapshotKind.periodic, equity_eur=D(100 + i % 7), cash_eur=D(0),
            exposure_eur=D(0), margin_used_eur=D(0),
        ))
    await db_session.flush()
    perf = await get_performance(db_session, portfolio.id, "1d", now=NOW)
    assert len(perf["series"]) <= MAX_SERIES_POINTS
    assert perf["series"][-1]["ts"] == start + timedelta(minutes=1199)
    assert perf["max_drawdown_pct"] == D("-5.6604")  # 106 -> 100, on every point


async def test_long_period_without_day_open_keeps_periodic_points(db_session, portfolio):
    await _snap(db_session, portfolio.id, NOW - timedelta(days=2), "100")
    await _snap(db_session, portfolio.id, NOW - timedelta(days=1), "90")
    perf = await get_performance(db_session, portfolio.id, "1m", now=NOW)
    assert [p["equity_eur"] for p in perf["series"]] == [D("100.00"), D("90.00")]


async def test_return_pcts_match_get_performance(db_session, series):
    """The batched return of «Costi agenti» equals get_performance's, period by period;
    a portfolio without snapshots has None."""
    import uuid

    empty = uuid.uuid4()
    for period in ("1d", "1w", "1m", "all"):
        got = await return_pcts(db_session, [series, empty, series], period, now=NOW)
        want = (await get_performance(db_session, series, period, now=NOW))["return_pct"]
        assert got == {series: want, empty: None}, period
    assert await return_pcts(db_session, [], "1m") == {}
    with pytest.raises(SMTError):
        await return_pcts(db_session, [series], "2y")


# --- owner 15/12 (revisione 1·G1): external cash flows are not a return --------------
# (the ledger is immutable and stamps a journal with the current time: the snapshots are
# placed around the journals' times)

async def _flow(session, portfolio_id, amount, *, asset="EUR"):
    """A DEPOSIT (amount > 0) or WITHDRAWAL (< 0) of `amount` in `asset`, now: its time."""
    from smtrading.ledger.models import AccountKind, JournalType
    from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal

    cash = await get_or_create_account(session, portfolio_id=portfolio_id, asset=asset,
                                       kind=AccountKind.cash)
    eq = await get_or_create_account(session, portfolio_id=None, asset=asset,
                                     kind=AccountKind.system_equity)
    j = await post_journal(
        session, type=JournalType.DEPOSIT if D(amount) > 0 else JournalType.WITHDRAWAL,
        author_type="admin", author_id="1",
        lines=[LineSpec(cash.id, D(amount)), LineSpec(eq.id, -D(amount))],
        allow_negative=frozenset({AccountKind.system_equity, AccountKind.cash}))
    return j.created_at


class _Rates:
    """0.5 EUR per USD, today and on any day."""

    async def get_fx_rate(self, base, quote):
        return {"EUR": D(1), "USD": D("0.5")}[base]

    async def get_fx_rate_on(self, base, quote, day):
        return await self.get_fx_rate(base, quote)


async def test_a_deposit_in_the_middle_is_not_a_return(db_session, portfolio):
    """Prices never move: 100 €, +100 € deposited, 200 €: return 0, no drawdown, and the
    batched return of «Costi agenti» says the same."""
    pid = portfolio.id
    t = await _flow(db_session, pid, "100")
    await _snap(db_session, pid, t - timedelta(days=2), "100", day_open=True)
    await _snap(db_session, pid, t - timedelta(days=1), "100", day_open=True)
    await _snap(db_session, pid, t + timedelta(days=1), "200", day_open=True)
    await _snap(db_session, pid, t + timedelta(days=1, hours=2), "200")
    now = t + timedelta(days=2)
    perf = await get_performance(db_session, pid, "1m", now=now, qs=_Rates())
    assert perf["return_pct"] == D("0.0000")  # it was +100% before 15/12
    assert perf["max_drawdown_pct"] == D("0.0000")
    assert perf["sharpe"] is None  # every day-over-day return is 0
    # the series stays the equity as it is (the chart above it nets the flows itself)
    assert [p["equity_eur"] for p in perf["series"]] == [D("100.00"), D("100.00"),
                                                         D("200.00")]
    assert await return_pcts(db_session, [pid], "1m", now=now, qs=_Rates()) == {
        pid: D("0.0000")}


async def test_a_usd_deposit_with_a_move_is_time_weighted(db_session, portfolio):
    """100 € -> 110 € (+10%), then 400 USD (200 € at 0.5) in, then 310 -> 294.50 (-5%):
    1.10 x 0.95 - 1 = +4.5%; drawdown -5%."""
    pid = portfolio.id
    t = await _flow(db_session, pid, "400", asset="USD")
    await _snap(db_session, pid, t - timedelta(days=2), "100", day_open=True)
    await _snap(db_session, pid, t - timedelta(microseconds=1), "110")  # just before it
    await _snap(db_session, pid, t + timedelta(days=1), "294.50", day_open=True)
    now = t + timedelta(days=2)
    perf = await get_performance(db_session, pid, "all", now=now, qs=_Rates())
    assert perf["return_pct"] == D("4.5000")
    assert perf["max_drawdown_pct"] == D("-5.0000")
    got = await return_pcts(db_session, [pid], "all", now=now, qs=_Rates())
    assert got == {pid: D("4.5000")}


async def test_flows_without_a_rate_give_no_figures(db_session, portfolio):
    """A USD deposit and no way to value it: no number rather than a wrong one."""
    pid = portfolio.id
    t = await _flow(db_session, pid, "100", asset="USD")
    await _snap(db_session, pid, t - timedelta(days=1), "100", day_open=True)
    await _snap(db_session, pid, t + timedelta(days=1), "150", day_open=True)
    now = t + timedelta(days=2)
    perf = await get_performance(db_session, pid, "1m", now=now)
    assert (perf["return_pct"], perf["max_drawdown_pct"], perf["sharpe"]) == (None,) * 3
    assert len(perf["series"]) == 2
    assert await return_pcts(db_session, [pid], "1m", now=now) == {pid: None}


async def test_a_flow_before_the_window_is_left_out(db_session, portfolio):
    pid = portfolio.id
    t = await _flow(db_session, pid, "100", asset="USD")  # no rate needed: not in range
    await _snap(db_session, pid, t + timedelta(days=1), "100", day_open=True)
    await _snap(db_session, pid, t + timedelta(days=2), "103", day_open=True)
    perf = await get_performance(db_session, pid, "1m", now=t + timedelta(days=3))
    assert perf["return_pct"] == D("3.0000")


class _MovedRates:
    """The dollar was worth 0.8 € on the day of the flow, 0.5 € today."""

    def __init__(self, dated: bool = True) -> None:
        self.dated = dated

    async def get_fx_rate(self, base, quote):
        return {"EUR": D(1), "USD": D("0.5")}[base]

    async def get_fx_rate_on(self, base, quote, day):
        if not self.dated:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "no dated rate", {})
        return {"EUR": D(1), "USD": D("0.8")}[base]


async def test_a_usd_deposit_is_valued_at_the_rate_of_its_day(db_session, portfolio):
    """Rilettura 15/12 point 1: an empty account, 1000 USD deposited (800 € that day,
    500 € at today's rate) 3 s before the next snapshot, 800 € after (no gain). At
    today's rate the period read (800 - 500) / (500 x 3/300) = +6000%; at the rate of the
    day it is 0."""
    pid = portfolio.id
    t = await _flow(db_session, pid, "1000", asset="USD")
    await _snap(db_session, pid, t - timedelta(seconds=297), "0", day_open=True)
    await _snap(db_session, pid, t + timedelta(seconds=3), "800")
    now = t + timedelta(days=1)
    perf = await get_performance(db_session, pid, "all", now=now, qs=_MovedRates())
    assert perf["return_pct"] == D("0.0000")
    assert perf["max_drawdown_pct"] == D("0.0000")
    assert await return_pcts(db_session, [pid], "all", now=now, qs=_MovedRates()) == {
        pid: D("0.0000")}


async def test_a_usd_flow_without_the_rate_of_its_day_gives_no_figures(db_session, portfolio):
    """Today's rate is there but not the one of the flow's day: no number, never one at
    today's rate."""
    pid = portfolio.id
    t = await _flow(db_session, pid, "1000", asset="USD")
    await _snap(db_session, pid, t - timedelta(seconds=297), "0", day_open=True)
    await _snap(db_session, pid, t + timedelta(seconds=3), "808")
    perf = await get_performance(db_session, pid, "all", now=t + timedelta(days=1),
                                 qs=_MovedRates(dated=False))
    assert (perf["return_pct"], perf["max_drawdown_pct"], perf["sharpe"]) == (None,) * 3


def test_stats_chain_the_periods_between_flows():
    """The maths alone: +10%, a deposit, -5%, a withdrawal, +2%: return, drawdown and
    Sharpe of the chained day returns, as if no money had moved."""
    from smtrading.performance.service import flow_neutral_stats

    t0 = NOW - timedelta(days=10)
    day = timedelta(days=1)
    rows = [(t0, SnapshotKind.day_open, D(100)),
            (t0 + day, SnapshotKind.day_open, D(110)),
            (t0 + 2 * day, SnapshotKind.day_open, D("294.50")),   # (110 + 200) x 0.95
            (t0 + 3 * day, SnapshotKind.day_open, D(204))]        # (294.50 - 94.50) x 1.02
    us = timedelta(microseconds=1)  # each flow just after a snapshot: the whole period at work
    flows = [{"ts": t0 + day + us, "eur": D(200)},
             {"ts": t0 + 2 * day + us, "eur": D("-94.50")}]
    ret, dd, sharpe = flow_neutral_stats(rows, flows)
    assert ret == D("6.5900")  # 1.1 x 0.95 x 1.02 = 1.0659
    assert dd == D("-5.0000")
    assert sharpe == D("4.9351")  # mean 2.3333% / sample stdev 7.5056% x sqrt(252)
    # without flows: the plain maths of before
    plain = flow_neutral_stats(rows[:2], [])
    assert plain == (D("10.0000"), D("0.0000"), None)
    # a flow halfway through a flat period: half of it was at work, still no gain
    mid = [(t0, SnapshotKind.periodic, D(100)), (t0 + day, SnapshotKind.periodic, D(150))]
    assert flow_neutral_stats(mid, [{"ts": t0 + day / 2, "eur": D(50)}])[0] == D("0.0000")
