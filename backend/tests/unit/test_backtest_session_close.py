"""The session-close exit of the backtests (intraday portfolios close before the session end):
every open position exits at the close of the last bar ending at or before (session close
- the safety minutes), no entries on the bars after it, market calendar applied (half days,
holidays)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from smtrading.backtest.engine import run_backtest
from smtrading.backtest.portfolio import run_portfolio_backtest
from smtrading.backtest.research import run_param_sweep, run_walk_forward
from smtrading.backtest.session_close import SessionClose, session_plan
from smtrading.fees.calculator import FeeRuleData
from smtrading.fees.models import FeeScope, FeeSide
from smtrading.marketdata.types import Bar
from smtrading.portfolios.models import DEFAULT_DAY_CLOSE_MINUTES

D = Decimal
M15 = timedelta(minutes=15)
# NASDAQ, November 2024 (EST, UTC-5): regular session 14:30-21:00 UTC; Thursday 28 is
# Thanksgiving (closed), Friday 29 closes early at 13:00 local (18:00 UTC)
REGULAR = (date(2024, 11, 25), date(2024, 11, 26), date(2024, 11, 27))
HALF_DAY = date(2024, 11, 29)
HOLIDAY = date(2024, 11, 28)
SC = SessionClose(minutes=10, step=M15, markets={"X": "NASDAQ", "Y": "NASDAQ"})


def rule() -> FeeRuleData:
    return FeeRuleData(
        id=uuid4(), scope=FeeScope.global_, scope_ref=None, side=FeeSide.both,
        currency="USD", fixed=D(0), pct=D(0), min_fee=None, max_fee=None, tiers=None,
        fx_pct=D(0), priority=0, active=True, created_at=datetime(2024, 1, 1, tzinfo=UTC))


def day_bars(day: date, end_hour: int = 21, start_price: float = 100.0) -> list[Bar]:
    """15-minute bars from 14:30 UTC up to the one ending at end_hour:00 UTC, rising."""
    out, t, p = [], datetime(day.year, day.month, day.day, 14, 30, tzinfo=UTC), start_price
    end = datetime(day.year, day.month, day.day, end_hour, tzinfo=UTC)
    while t + M15 <= end:
        out.append(Bar(ts=t, open=D(f"{p:.2f}"), high=D(f"{p + 0.02:.2f}"),
                       low=D(f"{p - 0.01:.2f}"), close=D(f"{p + 0.01:.2f}"), volume=D(1)))
        t, p = t + M15, p + 0.01
    return out


def week() -> list[Bar]:
    bars = []
    for i, d in enumerate(REGULAR):
        bars += day_bars(d, start_price=100 + 0.3 * i)
    return bars + day_bars(HALF_DAY, end_hour=18, start_price=101)


MOM = {"lookback": 1}  # rising closes: a buy signal on every bar, never a sell


def run(bars, session_close=None, strategy="momentum", params=None, **kw):
    return run_backtest({"X": bars}, strategy, dict(MOM if params is None else params),
                        initial_cash=D(10000), fee_rule=rule(), slippage_bps=0,
                        lot_by_symbol={"X": D(1)}, session_close=session_close, **kw)


def test_default_minutes_come_from_the_portfolio_column():
    from smtrading.portfolios.models import Portfolio
    col = Portfolio.__table__.c.day_close_minutes
    assert col.default.arg == DEFAULT_DAY_CLOSE_MINUTES
    assert col.server_default.arg.text == str(DEFAULT_DAY_CLOSE_MINUTES)


def test_plan_regular_half_day_and_holiday():
    bars = day_bars(REGULAR[0]) + day_bars(HOLIDAY) + day_bars(HALF_DAY, end_hour=21)
    plan = session_plan(bars, "NASDAQ", 10, M15)
    by_ts = {b.ts: p for b, p in zip(bars, plan, strict=True)}
    r = REGULAR[0]
    # regular: cutoff 20:50 UTC -> the 20:30 bar (ends 20:45) is the last, 20:45 is late
    assert by_ts[datetime(r.year, r.month, r.day, 20, 15, tzinfo=UTC)] == "open"
    assert by_ts[datetime(r.year, r.month, r.day, 20, 30, tzinfo=UTC)] == "last"
    assert by_ts[datetime(r.year, r.month, r.day, 20, 45, tzinfo=UTC)] == "closed"
    # half day: close 18:00 UTC, cutoff 17:50 -> the 17:30 bar is the last
    h = HALF_DAY
    assert by_ts[datetime(h.year, h.month, h.day, 17, 30, tzinfo=UTC)] == "last"
    assert by_ts[datetime(h.year, h.month, h.day, 17, 45, tzinfo=UTC)] == "closed"
    assert by_ts[datetime(h.year, h.month, h.day, 18, 0, tzinfo=UTC)] == "closed"
    # holiday: no session, no trading
    assert all(by_ts[b.ts] == "closed" for b in bars if b.ts.date() == HOLIDAY)


def test_plan_bars_before_the_open_are_closed():
    d = REGULAR[0]
    pre = Bar(ts=datetime(d.year, d.month, d.day, 14, 0, tzinfo=UTC), open=D(1), high=D(1),
              low=D(1), close=D(1), volume=D(1))
    assert session_plan([pre], "NASDAQ", 10, M15) == ["closed"]


def test_plan_without_a_calendar_is_none():
    assert session_plan(day_bars(REGULAR[0]), "CRYPTO", 10, M15) is None


def test_default_off_holds_overnight_and_is_unchanged():
    bars = week()
    off = run(bars)
    assert run(bars, session_close=None) == off
    assert off["metrics"]["trades"] == 0  # bought on day one, never sold
    assert "session_closes" not in off["metrics"]
    assert "session_close_minutes" not in off


def test_session_close_exits_every_day_and_never_holds_overnight():
    out = run(week(), session_close=SC)
    trades = out["trades"]
    assert len(trades) == 4 and out["metrics"]["session_closes"] == 4
    assert out["metrics"]["trades"] == 4
    assert out["session_close_minutes"] == 10
    for t in trades:
        assert t["exit"] == "session_close"
        assert t["entry_ts"].date() == t["exit_ts"].date()
    exits = [t["exit_ts"] for t in trades]
    assert [e.time().isoformat() for e in exits] == ["20:30:00"] * 3 + ["17:30:00"]
    # exit at the close of the last bar before the cutoff
    last = next(b for b in week() if b.ts == exits[0])
    assert trades[0]["exit_price"] == last.close
    # flat at the end: the final equity is cash
    pnl = sum((t["pnl"] for t in trades), D(0))
    assert out["equity"][-1]["equity"] == (D(10000) + pnl).quantize(D("0.0001"))


def test_no_entry_after_the_cutoff_and_re_entry_next_session():
    out = run(week(), session_close=SC)
    for t in out["trades"]:
        cutoff = datetime.combine(t["entry_ts"].date(), datetime.min.time(), UTC) + (
            timedelta(hours=17, minutes=50) if t["entry_ts"].date() == HALF_DAY
            else timedelta(hours=20, minutes=50))
        assert t["entry_ts"] + M15 <= cutoff
    # the signal of the late bar executes at the next session's first open
    assert out["trades"][1]["entry_ts"] == datetime(2024, 11, 26, 14, 30, tzinfo=UTC)


def test_holiday_bars_get_no_entries():
    bars = day_bars(REGULAR[2]) + day_bars(HOLIDAY, start_price=101)
    out = run(bars, session_close=SC)
    assert all(t["entry_ts"].date() != HOLIDAY for t in out["trades"])
    assert out["metrics"]["session_closes"] == 1


def test_signal_exits_before_the_cutoff_are_kept():
    # up then down: momentum sells on the first falling close, well before the cutoff
    bars = day_bars(REGULAR[0], end_hour=17)
    p = float(bars[-1].close)
    t = bars[-1].ts + M15
    while t + M15 <= datetime(2024, 11, 25, 21, tzinfo=UTC):
        bars.append(Bar(ts=t, open=D(f"{p:.2f}"), high=D(f"{p:.2f}"),
                        low=D(f"{p - 0.02:.2f}"), close=D(f"{p - 0.01:.2f}"), volume=D(1)))
        t, p = t + M15, p - 0.01
    out = run(bars, session_close=SC)
    assert [x["exit"] for x in out["trades"]] == ["signal"]
    assert out["metrics"]["session_closes"] == 0


def test_buy_and_hold_buys_each_session_open():
    out = run(week(), session_close=SC, strategy="buy_and_hold", params={})
    assert [t["entry_ts"].time().isoformat() for t in out["trades"]] == ["14:30:00"] * 4
    assert out["metrics"]["session_closes"] == 4


def test_market_without_calendar_is_warned_and_held():
    sc = SessionClose(minutes=10, step=M15, markets={"X": "CRYPTO"})
    out = run(week(), session_close=sc)
    assert "session_close_not_applicable:X" in out["warnings"]
    assert out["metrics"]["session_closes"] == 0 and out["metrics"]["trades"] == 0


def test_trade_from_warm_up_respected():
    bars = week()
    out = run(bars, session_close=SC, trade_from=datetime(2024, 11, 26, tzinfo=UTC))
    assert all(t["entry_ts"].date() >= date(2024, 11, 26) for t in out["trades"])
    assert out["metrics"]["session_closes"] == 3


def _pf(session_close=None):
    bars = week()
    return run_portfolio_backtest(
        {"X": bars, "Y": bars}, [{"strategy": "momentum", "params": MOM, "symbols": ["X"]},
                                 {"strategy": "momentum", "params": MOM, "symbols": ["Y"]}],
        initial_cash=D(10000), fee_rule=rule(), slippage_bps=0,
        lot_by_symbol={"X": D(1), "Y": D(1)},
        sizing={"risk_pct": 1, "stop_pct": 50, "max_weight_pct": 40},
        session_close=session_close)


def test_portfolio_backtest_session_close():
    off = _pf()
    assert "session_closes" not in off["metrics"]
    assert off["metrics"]["trades"] == 0
    on = _pf(SC)
    assert on["metrics"]["session_closes"] == 8 and on["metrics"]["trades"] == 8
    assert all(t["exit"] == "session_close" and t["entry_ts"].date() == t["exit_ts"].date()
               for t in on["trades"])
    assert on["session_close_minutes"] == 10


def test_walk_forward_passes_it_through():
    bars = week()
    kw = {"windows": 2, "is_pct": 50, "mode": "rolling", "metric": "sharpe",
          "initial_cash": D(10000), "fee_rule": rule(), "slippage_bps": 0,
          "lot_by_symbol": {"X": D(1)}, "max_combinations": 10}
    off = run_walk_forward({"X": bars}, "momentum", MOM, {}, **kw)
    assert "session_closes" not in off["oos_metrics"]
    on = run_walk_forward({"X": bars}, "momentum", MOM, {}, session_close=SC, **kw)
    assert on["oos_metrics"]["session_closes"] >= 1
    assert all("session_closes" in w["oos_metrics"] for w in on["windows"])
    assert on["session_close_minutes"] == 10


def test_param_sweep_passes_it_through():
    kw = {"metric": "sharpe", "sort": "metric", "initial_cash": D(10000),
          "fee_rule": rule(), "slippage_bps": 0, "lot_by_symbol": {"X": D(1)},
          "max_combinations": 10}
    on = run_param_sweep({"X": week()}, "momentum", {}, {"lookback": [1, 2]},
                         session_close=SC, **kw)
    assert all(r["metrics"]["session_closes"] >= 1 for r in on["rows"])
    off = run_param_sweep({"X": week()}, "momentum", {}, {"lookback": [1, 2]}, **kw)
    assert all("session_closes" not in r["metrics"] for r in off["rows"])
