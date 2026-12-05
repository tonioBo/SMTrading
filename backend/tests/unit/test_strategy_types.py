"""The strategy types added on 05/12/2026 (`backtest.strategy_types`): exact signals on
synthetic bars, no look-ahead, parameter checks, the generic trend filter and the probes
the «Segnali» page reads."""

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.backtest import strategies
from smtrading.backtest import strategy_types as X
from smtrading.common.errors import SMTError
from smtrading.marketdata.types import Bar
from smtrading.signals import service

D = Decimal
T0 = datetime(2024, 1, 1, tzinfo=UTC)  # a Monday
DAY = timedelta(days=1)


def bar(i, c, h=None, lo=None, o=None, v=1, t0=T0):
    c = D(str(c))
    return Bar(t0 + DAY * i, D(str(o)) if o is not None else c,
               D(str(h)) if h is not None else c, D(str(lo)) if lo is not None else c, c,
               D(str(v)))


def flat(closes, vols=None):
    return [bar(i, c, v=(vols[i] if vols else 1)) for i, c in enumerate(closes)]


def walk(n=400, seed=7):
    rnd = random.Random(seed)
    p, out = 100.0, []
    for i in range(n):
        o = p
        p = max(1.0, p * (1 + rnd.gauss(0.0002, 0.015)))
        h = max(o, p) * (1 + abs(rnd.gauss(0, 0.004)))
        lo = min(o, p) * (1 - abs(rnd.gauss(0, 0.004)))
        out.append(bar(i, round(p, 4), round(h, 4), round(lo, 4), round(o, 4),
                       rnd.randint(1000, 5000)))
    return out


def sig(bars, t, **p):
    return strategies.signals(bars, t, p)


def test_registry_lists_every_new_type():
    for t in X.IMPL:
        assert t in strategies.STRATEGIES
        assert t in service.SIGNAL_TYPES
        assert strategies.allowed_params(t)  # known, with its params


@pytest.mark.parametrize("t", list(X.IMPL))
def test_no_look_ahead(t):
    """A signal depends only on the bars up to it: the prefix's signals are the prefix of
    the full series' (turn_of_month: by its date only)."""
    bars = walk()
    full = sig(bars, t)
    for n in (60, 150, 280, 399):
        assert sig(bars[:n], t) == full[:n]


def test_bollinger_buys_under_the_lower_band_and_sells_over_the_middle():
    closes = [10] * 5 + [7, 9, 10.5, 10]
    s = sig(flat(closes), "bollinger", period=5, k=1)
    assert s[:5] == ["hold"] * 5  # no deviation: close == bands
    assert s[5] == "buy"  # 7 under 10 - 1 x sd
    assert s[7] == "sell"  # 10.5 over the 5-bar mean (9.3)
    # exit higher: middle + 2 deviations -> no sell at 10.5
    assert sig(flat(closes), "bollinger", period=5, k=1, exit_k=2)[7] == "hold"


def test_keltner_breaks_over_the_upper_band_and_exits_under_the_ema():
    rows = [bar(i, 10, 10.1, 9.9) for i in range(10)] + [bar(10, 12, 12, 10), bar(11, 9, 10, 9)]
    s = sig(rows, "keltner", period=5, k=1, atr_period=3)
    assert s[10] == "buy" and s[11] == "sell"


def test_macd_cross_matches_the_indicator_crosses():
    bars = walk()
    line, sigl, _ = strategies.indicators.macd([b.close for b in bars], 12, 26, 9)
    s = sig(bars, "macd_cross")
    for i in range(1, len(bars)):
        if None in (line[i - 1], sigl[i - 1]):
            assert s[i] == "hold"
            continue
        up = line[i - 1] <= sigl[i - 1] and line[i] > sigl[i]
        down = line[i - 1] >= sigl[i - 1] and line[i] < sigl[i]
        assert s[i] == ("buy" if up else "sell" if down else "hold")


def test_volume_breakout_needs_the_volume():
    closes = [10, 10, 10, 10, 11, 12]
    quiet = flat(closes, [100, 100, 100, 100, 120, 300])
    s = sig(quiet, "volume_breakout", lookback=3, exit_lookback=2, vol_period=3, vol_mult=2)
    assert s[4] == "hold"  # above the high, volume 120 not over 2 x 100
    assert s[5] == "buy"  # 300 over 2 x avg(100, 100, 120)
    assert sig(flat(closes, [0] * 6), "volume_breakout", lookback=3, exit_lookback=2,
               vol_period=3)[5] == "hold"  # no volume: never enters


def test_stochastic_and_ibs_levels():
    rows = [bar(i, 10, 11, 9) for i in range(5)] + [bar(5, 9.1, 11, 9), bar(6, 10.9, 11, 9)]
    s = sig(rows, "stochastic", period=5, smooth=1)
    assert s[5] == "buy" and s[6] == "sell"  # %K 5 then 95
    i = sig(rows, "ibs")
    assert i[0] == "hold" and i[5] == "buy" and i[6] == "sell"
    assert X.ibs_values([bar(0, 10)])[0] == 50  # high == low


def test_down_streak():
    s = sig([bar(0, 10, 10.5), bar(1, 9, 9.5), bar(2, 8, 8.5), bar(3, 7, 7.5),
             bar(4, 7.4, 7.6), bar(5, 7.7, 8)], "down_streak", days=3)
    assert s == ["hold", "hold", "hold", "buy", "hold", "sell"]  # 7.7 over 7.6


def test_high_52w():
    closes = [100, 90, 80, 96, 84]
    s = sig(flat(closes), "high_52w", lookback=3, enter_within=5, exit_within=10)
    assert s[:2] == ["hold", "hold"]  # warming up
    assert s[2] == "sell"  # 80 more than 10% under 100
    assert s[3] == "buy"  # 96 within 5% of max(90, 80, 96)
    assert s[4] == "sell"  # 84 more than 10% under 96


def test_supertrend_flips():
    rows = ([bar(i, 100 - i, 101 - i, 99 - i) for i in range(15)]
            + [bar(15 + i, 90 + 4 * i, 91 + 4 * i, 89 + 4 * i) for i in range(8)]
            + [bar(23 + i, 118 - 5 * i, 119 - 5 * i, 117 - 5 * i) for i in range(8)])
    s = sig(rows, "supertrend", atr_period=3, k=1)
    buys = [i for i, x in enumerate(s) if x == "buy"]
    sells = [i for i, x in enumerate(s) if x == "sell"]
    assert buys and sells and min(buys) >= 15 and max(sells) >= 23
    assert min(buys) < max(sells)


def test_turn_of_month_by_weekdays():
    # January 2024: weekdays 1..31; the 31st is a Wednesday (left 0), the 30th left 1
    jan = [Bar(datetime(2024, 1, d, tzinfo=UTC), D(1), D(1), D(1), D(1), D(1))
           for d in (2, 3, 4, 29, 30, 31)]
    feb = [Bar(datetime(2024, 2, d, tzinfo=UTC), D(1), D(1), D(1), D(1), D(1))
           for d in (1, 2, 5, 6)]
    s = sig(jan + feb, "turn_of_month", before=2, after=3)
    # the 29th: 2 weekdays left (not < 2), 21st weekday: still the exit window
    assert s == ["hold", "sell", "sell", "sell", "buy", "buy",
                 "hold", "hold", "sell", "sell"]
    assert X.month_position(datetime(2024, 2, 3).date()) == (19, 2)  # a Saturday: 19 weekdays left, counts as Friday the 2nd


@pytest.mark.parametrize("t,params", [
    ("bollinger", {"k": 0}), ("bollinger", {"k": 1, "exit_k": -1}),
    ("keltner", {"k": 0}), ("macd_cross", {"fast": 26, "slow": 12}),
    ("volume_breakout", {"vol_mult": 0}), ("stochastic", {"buy_below": 80}),
    ("ibs", {"buy_below": 90, "sell_above": 10}),
    ("high_52w", {"enter_within": 20, "exit_within": 10}),
    ("supertrend", {"k": 0}), ("turn_of_month", {"before": 9, "after": 9}),
    ("down_streak", {"days": 0}), ("ibs", {"nope": 1}),
])
def test_invalid_params(t, params):
    with pytest.raises(SMTError):
        strategies.validate_params(t, params)


def test_trend_filter_on_every_type():
    bars = walk()
    for t in X.IMPL:
        plain = sig(bars, t)
        filtered = sig(bars, t, sma_filter=50)
        sma = strategies.indicators.sma([b.close for b in bars], 50)
        for i, (a, b) in enumerate(zip(plain, filtered, strict=True)):
            if a == "buy" and (sma[i] is None or bars[i].close <= sma[i]):
                assert b == "hold"
            else:
                assert a == b
        assert strategies.min_bars(t, strategies.validate_params(t, {"sma_filter": 300})) >= 300


@pytest.mark.parametrize("t", list(X.IMPL))
def test_probes_describe_the_last_bar(t):
    bars = walk()
    p = strategies.validate_params(t, {})
    e = X.entry(t, p, bars)
    x = X.exit_rule(t, p, bars)
    assert e.indicator and e.direction in ("below", "above", "cross_up")
    assert e.value is not None and e.threshold is not None
    assert x.rule and x.direction in ("below", "above") and x.threshold is not None
    value, threshold, fired = service._evaluate(t, p, bars)
    assert (value, threshold) == (e.value, e.threshold)
    assert fired == (strategies.signals(bars, t, p)[-1] == "buy")
    out = service._exit(t, p, bars)
    assert out["triggered"] == (strategies.signals(bars, t, p)[-1] == "sell")


def test_volume_condition_is_shown_as_a_filter():
    bars = walk()
    p = strategies.validate_params("volume_breakout", {"sma_filter": 20})
    rules = [f["rule"] for f in service._filters("volume_breakout", p, bars)]
    assert rules == ["Volume sopra 1,5 × media 20", "Chiusura sopra SMA 20"]
