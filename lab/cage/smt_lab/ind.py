"""Indicators for strategy code: the same definitions as SMTrading's (marketdata/indicators.py
and backtest/strategy_types.py), in floats. Series in, Series out, NaN where not yet defined."""

import math

import numpy as np
import pandas as pd


def _out(values, like: pd.Series) -> pd.Series:
    return pd.Series(values, index=like.index, dtype="float64")


def sma(s: pd.Series, period: int) -> pd.Series:
    return s.astype("float64").rolling(period).mean()


def _ema_list(v: list[float], period: int) -> list[float]:
    out = [math.nan] * len(v)
    first = next((i for i, x in enumerate(v) if not math.isnan(x)), None)
    if first is None or len(v) - first < period:
        return out
    seed_at = first + period - 1
    prev = sum(v[first:seed_at + 1]) / period
    out[seed_at] = prev
    a = 2 / (period + 1)
    for i in range(seed_at + 1, len(v)):
        prev = a * v[i] + (1 - a) * prev
        out[i] = prev
    return out


def ema(s: pd.Series, period: int) -> pd.Series:
    """alpha = 2/(period+1), seeded with the SMA of the first ``period`` values."""
    return _out(_ema_list(s.astype("float64").tolist(), period), s)


def rsi(s: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI; the first value at index ``period``."""
    v = s.astype("float64").tolist()
    n = len(v)
    out = [math.nan] * n
    if n <= period:
        return _out(out, s)
    g = [0.0] + [max(v[i] - v[i - 1], 0.0) for i in range(1, n)]
    lo = [0.0] + [max(v[i - 1] - v[i], 0.0) for i in range(1, n)]
    ag, al = sum(g[1:period + 1]) / period, sum(lo[1:period + 1]) / period
    for i in range(period, n):
        if i > period:
            ag = (ag * (period - 1) + g[i]) / period
            al = (al * (period - 1) + lo[i]) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return _out(out, s)


def macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    """(line, signal, hist)."""
    v = s.astype("float64").tolist()
    line = [a - b for a, b in zip(_ema_list(v, fast), _ema_list(v, slow), strict=True)]
    sig = _ema_list(line, signal)
    return _out(line, s), _out(sig, s), _out([a - b for a, b in zip(line, sig, strict=True)], s)


def bollinger(s: pd.Series, period: int = 20, k: float = 2):
    """(mid, upper, lower) with the population standard deviation."""
    x = s.astype("float64")
    mid = x.rolling(period).mean()
    band = k * x.rolling(period).std(ddof=0)
    return mid, mid + band, mid - band


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14) -> pd.Series:
    """True range smoothed with Wilder; the first value (index period-1) is the mean."""
    h, lo_, c = (x.astype("float64").tolist() for x in (high, low, close))
    n = len(c)
    out = [math.nan] * n
    if n < period:
        return _out(out, close)
    tr = [h[0] - lo_[0]] + [max(h[i] - lo_[i], abs(h[i] - c[i - 1]), abs(lo_[i] - c[i - 1]))
                            for i in range(1, n)]
    prev = sum(tr[:period]) / period
    out[period - 1] = prev
    for i in range(period, n):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return _out(out, close)


def _pct(num: np.ndarray, den: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(den == 0, 50.0, num / den * 100)


def ibs(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """Where the close sits in the day's range, 0-100 (50 when high == low)."""
    h, lo_, c = (x.astype("float64").to_numpy() for x in (high, low, close))
    return _out(_pct(c - lo_, h - lo_), close)


def stochastic_k(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14,
                 smooth: int = 3) -> pd.Series:
    hh = high.astype("float64").rolling(period).max().to_numpy()
    ll = low.astype("float64").rolling(period).min().to_numpy()
    raw = _out(_pct(close.astype("float64").to_numpy() - ll, hh - ll), close)
    raw[np.isnan(hh)] = math.nan
    return raw.rolling(smooth).mean()


def roc(s: pd.Series, period: int) -> pd.Series:
    """Percent change over ``period`` bars."""
    return s.astype("float64").pct_change(period) * 100


def highest(s: pd.Series, period: int) -> pd.Series:
    return s.astype("float64").rolling(period).max()


def lowest(s: pd.Series, period: int) -> pd.Series:
    return s.astype("float64").rolling(period).min()


__all__ = ["atr", "bollinger", "ema", "highest", "ibs", "lowest", "macd", "roc", "rsi", "sma",
           "stochastic_k"]
