"""Promotion criteria of a lab strategy, measured by SMTrading."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from smtrading.lab.criteria import TradeResult, measure

D = Decimal
START = date(2026, 1, 5)  # a Monday


def day(n):
    return datetime.combine(START + timedelta(days=n), datetime.min.time(), tzinfo=UTC)


def trades(values, open_unreal=None):
    out = [TradeResult(closed_at=day(i + 1), net_eur=D(str(v)), unrealized_eur=D(0))
           for i, v in enumerate(values)]
    if open_unreal is not None:
        out.append(TradeResult(closed_at=None, net_eur=None, unrealized_eur=D(str(open_unreal))))
    return out


def after_trading_days(n):
    d, k = START, 0
    while k < n:
        d += timedelta(days=1)
        k += d.weekday() < 5
    return d


def test_all_met_exactly_at_thresholds():
    # 10 trades: +0.001 net in total, drawdown exactly 400 = 10 % of 4000, ratio 0.5
    vals = [-400, 200, 100, 100, 0.0001, 0.0001, 0.0001, 0.0001, 0.0001, 0.0005]
    c = measure(trades(vals), since=START, today=after_trading_days(20),
                holdout_mean=D("0.0002"))
    assert c.trading_days == 20 and c.closed_trades == 10
    assert c.max_drawdown_pct == D("10.00")
    assert c.net_pnl_eur > 0
    assert c.live_vs_holdout == D("0.5")
    assert c.met == {"giorni": True, "operazioni": True, "netto": True, "drawdown": True,
                     "vivo_vs_storico": True}
    assert c.all_met and not c.stale


def test_under_ten_trades_ratio_not_judged():
    c = measure(trades([10] * 9), since=START, today=after_trading_days(25), holdout_mean=D(50))
    assert c.live_vs_holdout is None
    assert not c.met["operazioni"] and not c.met["vivo_vs_storico"] and not c.all_met


def test_drawdown_on_4000_base_includes_open_position():
    c = measure(trades([100] * 10, open_unreal=-600), since=START,
                today=after_trading_days(30), holdout_mean=D(10))
    assert c.max_drawdown_pct == D("15.00") and not c.met["drawdown"]


def test_net_must_be_positive():
    c = measure(trades([10, -10] * 5), since=START, today=after_trading_days(30),
                holdout_mean=D(1))
    assert c.net_pnl_eur == 0 and not c.met["netto"]


def test_stale_after_60_days():
    c = measure(trades([1] * 3), since=START, today=after_trading_days(60), holdout_mean=None)
    assert c.stale
    assert not measure(trades([1] * 3), since=START, today=after_trading_days(59),
                       holdout_mean=None).stale


def test_reale_ready_needs_20_clean_days():
    vals = [50] * 10
    ok = measure(trades(vals), since=START, today=after_trading_days(45), holdout_mean=D(50),
                 new_since=after_trading_days(25), errors_since_new=0)
    assert ok.reale_ready
    early = measure(trades(vals), since=START, today=after_trading_days(44), holdout_mean=D(50),
                    new_since=after_trading_days(25), errors_since_new=0)
    assert not early.reale_ready
    broken = measure(trades(vals), since=START, today=after_trading_days(45),
                     holdout_mean=D(50), new_since=after_trading_days(25), errors_since_new=1)
    assert not broken.reale_ready
