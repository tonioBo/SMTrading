"""The strategy types added on 05/12/2026 (Matteo: «aggiungili tutti subito quelli
possibili»): long-only, one symbol at a time, from the bar's OHLCV only, signal at the
close and execution at the next open like the first six (`backtest.strategies`).

Each type has `signals(bars, params)` (buy / sell / hold per bar, from the bars up to it)
and two probes for the «Segnali» page and `get_active_signals`: `entry` (the indicator, its
value and the threshold of the entry rule on the last bar, with a direction: below | above
| cross_up) and `exit` (the exit rule on the last bar: rule, value, threshold, direction).
Whether a rule fires is always the backtester's (`signals`), never the probe's arithmetic.
`extra` lists entry conditions besides the main one (volume_breakout's volume), shown as
filters.

- bollinger: buy on a close below the lower band (SMA `period` - `k` standard deviations),
  sell on a close above SMA `period` + `exit_k` standard deviations (0: the middle band).
- keltner: buy on a close above EMA `period` + `k` × ATR(`atr_period`), sell on a close
  below the EMA.
- macd_cross: buy when the MACD line (EMA `fast` - EMA `slow`) crosses above its signal
  line (EMA `signal` of the line), sell on the opposite cross.
- volume_breakout: breakout (close above the highest high of the previous `lookback`
  bars) only when the bar's volume is above `vol_mult` × the average volume of the
  previous `vol_period` bars; sell on a close below the lowest low of the previous
  `exit_lookback` bars. Without volume (0) it never enters.
- stochastic: %K = SMA `smooth` of (close - lowest low) / (highest high - lowest low) ×
  100 over `period` bars (50 when the range is 0); buy below `buy_below`, sell above
  `sell_above`.
- ibs: internal bar strength (close - low) / (high - low) × 100 (50 when high = low);
  buy below `buy_below`, sell above `sell_above`.
- down_streak: buy after `days` closes in a row each lower than the one before; sell on
  a close above the previous bar's high.
- high_52w: buy on a close within `enter_within` % of the highest high of the last
  `lookback` bars (this one included), sell on a close more than `exit_within` % under it.
- supertrend: the ATR(`atr_period`) × `k` trailing bands around (high + low) / 2; buy when
  the trend turns up (close above the previous upper band), sell when it turns down (close
  under the previous lower band).
- combinata (12/12, Ricerca notturna): an entry piece × an exit piece, a stop and a time exit
  (`backtest.combinata`).
- turn_of_month: calendar. Buy at the close of a day with fewer than `before` weekdays
  left in its month, sell from the close of the `after`-th weekday of the month. Weekdays,
  not exchange days: a holiday shifts it by a day; on crypto, weekends count as the
  surrounding weekdays.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
from typing import Any, Literal

from smtrading.marketdata import indicators
from smtrading.marketdata.types import Bar

Signal = Literal["buy", "sell", "hold"]
D50 = Decimal(50)
D100 = Decimal(100)

DEFAULTS: dict[str, dict[str, Any]] = {
    "bollinger": {"period": 20, "k": Decimal(2), "exit_k": Decimal(0)},
    "keltner": {"period": 20, "k": Decimal(2), "atr_period": 14},
    "macd_cross": {"fast": 12, "slow": 26, "signal": 9},
    "volume_breakout": {"lookback": 20, "exit_lookback": 10, "vol_period": 20,
                        "vol_mult": Decimal("1.5")},
    "stochastic": {"period": 14, "smooth": 3, "buy_below": Decimal(20),
                   "sell_above": Decimal(80)},
    "ibs": {"buy_below": Decimal(20), "sell_above": Decimal(80)},
    "down_streak": {"days": 3},
    "high_52w": {"lookback": 252, "enter_within": Decimal(5), "exit_within": Decimal(15)},
    "supertrend": {"atr_period": 10, "k": Decimal(3)},
    "turn_of_month": {"before": 2, "after": 3},
}
# value kinds beyond the defaults' (see strategies._KINDS)
KINDS = {"exit_k": "signed"}
# the oscillators shown with one decimal on the «Segnali» page (levels, not prices)
LEVELS = frozenset({"stochastic", "ibs"})


def check(strategy: str, p: dict[str, Any]) -> str | None:
    """A message when the parameters contradict each other, else None."""
    if strategy == "bollinger" and (p["k"] <= 0 or p["exit_k"] <= -p["k"]):
        return "k must be above 0 and exit_k above -k"
    if strategy == "keltner" and p["k"] <= 0:
        return "k must be above 0"
    if strategy == "macd_cross" and p["fast"] >= p["slow"]:
        return "fast must be lower than slow"
    if strategy == "volume_breakout" and p["vol_mult"] <= 0:
        return "vol_mult must be above 0"
    if strategy in ("stochastic", "ibs") and p["buy_below"] >= p["sell_above"]:
        return "buy_below must be lower than sell_above"
    if strategy == "high_52w" and p["enter_within"] > p["exit_within"]:
        return "enter_within must not be higher than exit_within"
    if strategy == "supertrend" and p["k"] <= 0:
        return "k must be above 0"
    if strategy == "turn_of_month" and (p["before"] > 10 or p["after"] > 15
                                        or p["before"] + p["after"] > 15):
        return "before at most 10, after at most 15, before + after at most 15"
    return None


def min_bars(strategy: str, p: dict[str, Any]) -> int:
    if strategy == "bollinger":
        return p["period"]
    if strategy == "keltner":
        return max(p["period"], p["atr_period"])
    if strategy == "macd_cross":
        return p["slow"] + p["signal"]
    if strategy == "volume_breakout":
        return max(p["lookback"], p["exit_lookback"], p["vol_period"]) + 1
    if strategy == "stochastic":
        return p["period"] + p["smooth"] - 1
    if strategy == "down_streak":
        return p["days"] + 1
    if strategy == "high_52w":
        return p["lookback"]
    if strategy == "supertrend":
        return p["atr_period"] + 1
    return 1  # ibs, turn_of_month


# --- indicators ------------------------------------------------------------------------

def _pct(num: Decimal, den: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 34
        return D50 if den == 0 else (num / den * D100).quantize(Decimal("1E-8"))


def ibs_values(bars: list[Bar]) -> list[Decimal]:
    return [_pct(b.close - b.low, b.high - b.low) for b in bars]


def stochastic_k(bars: list[Bar], period: int, smooth: int) -> list[Decimal | None]:
    raw: list[Decimal] = []
    first = period - 1
    for i in range(first, len(bars)):
        window = bars[i - period + 1 : i + 1]
        lo, hi = min(b.low for b in window), max(b.high for b in window)
        raw.append(_pct(bars[i].close - lo, hi - lo))
    k = indicators.sma(raw, smooth) if raw else []
    return [None] * min(first, len(bars)) + list(k)


def keltner_upper(bars: list[Bar], period: int, k: Decimal, atr_period: int):
    ema = indicators.ema([b.close for b in bars], period)
    atr = indicators.atr(bars, atr_period)
    upper = [None if e is None or a is None else e + k * a for e, a in zip(ema, atr, strict=True)]
    return ema, upper


def streaks(bars: list[Bar]) -> list[int]:
    """Closes in a row each lower than the one before, ending at every bar."""
    out, n = [], 0
    for i, b in enumerate(bars):
        n = n + 1 if i > 0 and b.close < bars[i - 1].close else 0
        out.append(n)
    return out


def avg_volume_before(bars: list[Bar], period: int) -> list[Decimal | None]:
    """The average volume of the `period` bars before each bar (this one excluded)."""
    vols = [b.volume for b in bars]
    sma = indicators.sma(vols, period)
    return [None] + sma[:-1] if bars else []


def supertrend_bands(bars: list[Bar], atr_period: int, k: Decimal):
    """(final upper band, final lower band, trend) per bar; trend +1 up, -1 down, 0 not
    yet known (before the first close outside the bands)."""
    atr = indicators.atr(bars, atr_period)
    n = len(bars)
    up: list[Decimal | None] = [None] * n
    dn: list[Decimal | None] = [None] * n
    trend = [0] * n
    for i, b in enumerate(bars):
        if atr[i] is None:
            continue
        mid = (b.high + b.low) / 2
        bu, bd = mid + k * atr[i], mid - k * atr[i]
        pu, pd = (up[i - 1], dn[i - 1]) if i > 0 else (None, None)
        prev_close = bars[i - 1].close if i > 0 else None
        up[i] = bu if pu is None or bu < pu or prev_close > pu else pu
        dn[i] = bd if pd is None or bd > pd or prev_close < pd else pd
        t = trend[i - 1] if i > 0 else 0
        if pu is not None and b.close > pu:
            t = 1
        elif pd is not None and b.close < pd:
            t = -1
        trend[i] = t
    return up, dn, trend


def _weekdays_between(a: date, b: date) -> int:
    """Weekdays d with a < d <= b."""
    n, d = 0, a + timedelta(days=1)
    while d <= b:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


def month_position(day: date) -> tuple[int, int]:
    """(weekdays left in the month after `day`, the weekday's position in the month from
    1; a weekend day counts as the weekday before it, 0 before the first weekday)."""
    nxt = date(day.year + day.month // 12, day.month % 12 + 1, 1)
    left = _weekdays_between(day, nxt - timedelta(days=1))
    pos = _weekdays_between(day.replace(day=1) - timedelta(days=1), day)
    return left, pos


# --- signals ---------------------------------------------------------------------------

def _levels(values: list[Decimal | None], buy_below: Decimal, sell_above: Decimal):
    out: list[Signal] = []
    for v in values:
        out.append("hold" if v is None else "buy" if v < buy_below
                   else "sell" if v > sell_above else "hold")
    return out


def bollinger(bars: list[Bar], p: dict) -> list[Signal]:
    closes = [b.close for b in bars]
    _, _, lower = indicators.bollinger(closes, p["period"], p["k"])
    _, exit_line, _ = indicators.bollinger(closes, p["period"], p["exit_k"])
    out: list[Signal] = []
    for c, lo, ex in zip(closes, lower, exit_line, strict=True):
        out.append("hold" if lo is None else "buy" if c < lo else "sell" if c > ex else "hold")
    return out


def keltner(bars: list[Bar], p: dict) -> list[Signal]:
    ema, upper = keltner_upper(bars, p["period"], p["k"], p["atr_period"])
    out: list[Signal] = []
    for b, e, u in zip(bars, ema, upper, strict=True):
        out.append("hold" if e is None or u is None else "buy" if b.close > u
                   else "sell" if b.close < e else "hold")
    return out


def macd_cross(bars: list[Bar], p: dict) -> list[Signal]:
    line, sig, _ = indicators.macd([b.close for b in bars], p["fast"], p["slow"], p["signal"])
    out: list[Signal] = ["hold"] * len(bars)
    for i in range(1, len(bars)):
        m0, s0, m1, s1 = line[i - 1], sig[i - 1], line[i], sig[i]
        if None in (m0, s0, m1, s1):
            continue
        if m0 <= s0 and m1 > s1:
            out[i] = "buy"
        elif m0 >= s0 and m1 < s1:
            out[i] = "sell"
    return out


def volume_breakout(bars: list[Bar], p: dict) -> list[Signal]:
    avg = avg_volume_before(bars, p["vol_period"])
    lb, ex = p["lookback"], p["exit_lookback"]
    out: list[Signal] = ["hold"] * len(bars)
    for i, b in enumerate(bars):
        above = i >= lb and b.close > max(x.high for x in bars[i - lb : i])
        loud = avg[i] is not None and avg[i] > 0 and b.volume > p["vol_mult"] * avg[i]
        if above and loud:
            out[i] = "buy"
        elif i >= ex and b.close < min(x.low for x in bars[i - ex : i]):
            out[i] = "sell"
    return out


def stochastic(bars: list[Bar], p: dict) -> list[Signal]:
    return _levels(stochastic_k(bars, p["period"], p["smooth"]), p["buy_below"],
                   p["sell_above"])


def ibs(bars: list[Bar], p: dict) -> list[Signal]:
    return _levels(ibs_values(bars), p["buy_below"], p["sell_above"])


def down_streak(bars: list[Bar], p: dict) -> list[Signal]:
    s = streaks(bars)
    out: list[Signal] = ["hold"] * len(bars)
    for i, b in enumerate(bars):
        if s[i] >= p["days"]:
            out[i] = "buy"
        elif i > 0 and b.close > bars[i - 1].high:
            out[i] = "sell"
    return out


def _high(bars: list[Bar], i: int, lookback: int) -> Decimal | None:
    return None if i < lookback - 1 else max(b.high for b in bars[i - lookback + 1 : i + 1])


def high_52w(bars: list[Bar], p: dict) -> list[Signal]:
    enter = 1 - p["enter_within"] / D100
    leave = 1 - p["exit_within"] / D100
    out: list[Signal] = []
    for i, b in enumerate(bars):
        hh = _high(bars, i, p["lookback"])
        out.append("hold" if hh is None else "buy" if b.close >= hh * enter
                   else "sell" if b.close < hh * leave else "hold")
    return out


def supertrend(bars: list[Bar], p: dict) -> list[Signal]:
    _, _, trend = supertrend_bands(bars, p["atr_period"], p["k"])
    out: list[Signal] = ["hold"] * len(bars)
    for i in range(1, len(bars)):
        if trend[i] == 1 and trend[i - 1] != 1:
            out[i] = "buy"
        elif trend[i] == -1 and trend[i - 1] != -1:
            out[i] = "sell"
    return out


def turn_of_month(bars: list[Bar], p: dict) -> list[Signal]:
    out: list[Signal] = []
    for b in bars:
        left, pos = month_position(b.ts.date())
        out.append("buy" if left < p["before"] else "sell" if pos >= p["after"] else "hold")
    return out


IMPL: dict[str, Callable[[list[Bar], dict], list[Signal]]] = {
    "bollinger": bollinger,
    "keltner": keltner,
    "macd_cross": macd_cross,
    "volume_breakout": volume_breakout,
    "stochastic": stochastic,
    "ibs": ibs,
    "down_streak": down_streak,
    "high_52w": high_52w,
    "supertrend": supertrend,
    "turn_of_month": turn_of_month,
}


# --- probes ----------------------------------------------------------------------------

@dataclass(frozen=True)
class Entry:
    indicator: str
    direction: str  # below | above | cross_up
    value: Decimal | None
    threshold: Decimal | None
    extra: list[dict] = field(default_factory=list)  # {rule, value, threshold, passed}


@dataclass(frozen=True)
class Exit:
    rule: str
    direction: str  # below: fires under the threshold; above: over it
    value: Decimal | None
    threshold: Decimal | None


def _it(d: Decimal) -> str:
    return format(d.normalize(), "f").replace(".", ",")


def _dev(k: Decimal) -> str:
    return "" if k == 0 else f" {'+' if k > 0 else '-'} {_it(abs(k))} dev."


def entry(strategy: str, p: dict, bars: list[Bar]) -> Entry:
    i = len(bars) - 1
    b = bars[i]
    closes = [x.close for x in bars]
    if strategy == "bollinger":
        lower = indicators.bollinger(closes, p["period"], p["k"])[2][i]
        return Entry(f"Chiusura / banda bassa {p['period']} ({_it(p['k'])} dev.)", "below",
                     b.close, lower)
    if strategy == "keltner":
        upper = keltner_upper(bars, p["period"], p["k"], p["atr_period"])[1][i]
        return Entry(f"Chiusura / Keltner alta {p['period']}", "above", b.close, upper)
    if strategy == "macd_cross":
        line, sig, _ = indicators.macd(closes, p["fast"], p["slow"], p["signal"])
        return Entry(f"MACD {p['fast']}-{p['slow']} / segnale {p['signal']}", "cross_up",
                     line[i], sig[i])
    if strategy == "volume_breakout":
        lb = p["lookback"]
        hh = max(x.high for x in bars[i - lb : i]) if i >= lb else None
        avg = avg_volume_before(bars, p["vol_period"])[i]
        need = None if avg is None else p["vol_mult"] * avg
        extra = [{"rule": f"Volume sopra {_it(p['vol_mult'])} × media {p['vol_period']}",
                  "value": b.volume, "threshold": need,
                  "passed": need is not None and need > 0 and b.volume > need}]
        return Entry(f"Chiusura / massimo {lb}", "above", b.close, hh, extra)
    if strategy == "stochastic":
        return Entry(f"Stocastico {p['period']}", "below",
                     stochastic_k(bars, p["period"], p["smooth"])[i], p["buy_below"])
    if strategy == "ibs":
        return Entry("IBS", "below", ibs_values(bars)[i], p["buy_below"])
    if strategy == "down_streak":
        return Entry("Chiusure in calo di fila", "above", Decimal(streaks(bars)[i]),
                     Decimal(p["days"]))
    if strategy == "high_52w":
        hh = _high(bars, i, p["lookback"])
        level = None if hh is None else hh * (1 - p["enter_within"] / D100)
        return Entry(f"Chiusura / {_it(D100 - p['enter_within'])}% del massimo "
                     f"{p['lookback']}", "above", b.close, level)
    if strategy == "supertrend":
        up, dn, trend = supertrend_bands(bars, p["atr_period"], p["k"])
        # to turn up: the close above the previous upper band; already up: the lower band
        level = dn[i] if trend[i] == 1 else (up[i - 1] if i > 0 else None)
        return Entry(f"Chiusura / Supertrend {p['atr_period']} × {_it(p['k'])}", "above",
                     b.close, level)
    if strategy == "turn_of_month":
        left, _ = month_position(b.ts.date())
        return Entry("Giorni feriali alla fine del mese", "below", Decimal(left),
                     Decimal(p["before"] - 1))
    raise KeyError(strategy)


def exit_rule(strategy: str, p: dict, bars: list[Bar]) -> Exit:
    i = len(bars) - 1
    b = bars[i]
    closes = [x.close for x in bars]
    if strategy == "bollinger":
        line = indicators.bollinger(closes, p["period"], p["exit_k"])[1][i]
        return Exit(f"Chiusura sopra media {p['period']}{_dev(p['exit_k'])}", "above",
                    b.close, line)
    if strategy == "keltner":
        ema = keltner_upper(bars, p["period"], p["k"], p["atr_period"])[0][i]
        return Exit(f"Chiusura sotto EMA {p['period']}", "below", b.close, ema)
    if strategy == "macd_cross":
        line, sig, _ = indicators.macd(closes, p["fast"], p["slow"], p["signal"])
        return Exit("MACD sotto la linea del segnale", "below", line[i], sig[i])
    if strategy == "volume_breakout":
        n = p["exit_lookback"]
        lo = min(x.low for x in bars[i - n : i]) if i >= n else None
        return Exit(f"Chiusura sotto minimo {n}", "below", b.close, lo)
    if strategy == "stochastic":
        return Exit(f"Stocastico {p['period']} sopra {_it(p['sell_above'])}", "above",
                    stochastic_k(bars, p["period"], p["smooth"])[i], p["sell_above"])
    if strategy == "ibs":
        return Exit(f"IBS sopra {_it(p['sell_above'])}", "above", ibs_values(bars)[i],
                    p["sell_above"])
    if strategy == "down_streak":
        prev = bars[i - 1].high if i > 0 else None
        return Exit("Chiusura sopra il massimo del giorno prima", "above", b.close, prev)
    if strategy == "high_52w":
        hh = _high(bars, i, p["lookback"])
        level = None if hh is None else hh * (1 - p["exit_within"] / D100)
        return Exit(f"Chiusura oltre {_it(p['exit_within'])}% sotto il massimo "
                    f"{p['lookback']}", "below", b.close, level)
    if strategy == "supertrend":
        _, dn, _ = supertrend_bands(bars, p["atr_period"], p["k"])
        return Exit("Chiusura sotto Supertrend", "below", b.close,
                    dn[i - 1] if i > 0 else None)
    if strategy == "turn_of_month":
        _, pos = month_position(b.ts.date())
        return Exit(f"Dal giorno feriale {p['after']} del mese", "above", Decimal(pos),
                    Decimal(p["after"] - 1))
    raise KeyError(strategy)


# --- combinata (Ricerca notturna, 12/12): registered last, it reuses the helpers above ----
from smtrading.backtest import combinata as _combinata

DEFAULTS[_combinata.TYPE] = dict(_combinata.DEFAULTS)
KINDS.update(_combinata.KINDS)
# categorical parameters: the allowed values (`strategies._norm`)
CHOICES: dict[str, tuple[str, ...]] = dict(_combinata.CHOICES)
IMPL[_combinata.TYPE] = _combinata.signals
_check_base, _min_bars_base, _entry_base, _exit_base = check, min_bars, entry, exit_rule


def check(strategy: str, p: dict[str, Any]) -> str | None:
    return _combinata.check(p) if strategy == _combinata.TYPE else _check_base(strategy, p)


def min_bars(strategy: str, p: dict[str, Any]) -> int:
    return _combinata.min_bars(p) if strategy == _combinata.TYPE else _min_bars_base(strategy, p)


def entry(strategy: str, p: dict, bars: list[Bar]) -> Entry:
    return _combinata.entry(p, bars) if strategy == _combinata.TYPE else _entry_base(strategy, p, bars)


def exit_rule(strategy: str, p: dict, bars: list[Bar]) -> Exit:
    return _combinata.exit_rule(p, bars) if strategy == _combinata.TYPE else _exit_base(strategy, p, bars)
