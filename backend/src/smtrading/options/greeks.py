"""Black-Scholes (spec opzioni §2): the greeks and the implied volatility of a contract
when Alpaca gives none (no trades, indicative feed). Pure; only for display and for the
risk's delta, never to execute. European formulas on American contracts (no dividends):
an approximation, labelled «calcolate» where shown."""

import math
from dataclasses import dataclass
from decimal import Decimal

_Q = Decimal("0.000001")
IV_LOW, IV_HIGH, IV_ITERATIONS = 0.0001, 5.0, 100


@dataclass(frozen=True)
class Greeks:
    price: Decimal
    delta: Decimal
    gamma: Decimal
    theta: Decimal  # per calendar day
    vega: Decimal  # per volatility point (1 %)
    rho: Decimal  # per rate point (1 %)


def _n(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _pdf(x: float) -> float:
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def _d(q: float) -> Decimal:
    return Decimal(repr(q)).quantize(_Q)


def _check(spot, strike, years, vol) -> tuple[float, float, float, float]:
    s, k, t, v = float(spot), float(strike), float(years), float(vol)
    if s <= 0 or k <= 0 or t < 0 or v < 0:
        raise ValueError("spot e strike positivi, tempo e volatilità non negativi")
    return s, k, t, v


def intrinsic(right: str, strike: Decimal, spot: Decimal) -> Decimal:
    value = spot - strike if right == "call" else strike - spot
    return max(value, Decimal(0))


def _price(s: float, k: float, t: float, r: float, v: float, right: str) -> float:
    if t == 0 or v == 0:
        fwd = s - k * math.exp(-r * t)
        return max(fwd, 0.0) if right == "call" else max(-fwd, 0.0)
    d1 = (math.log(s / k) + (r + v * v / 2) * t) / (v * math.sqrt(t))
    d2 = d1 - v * math.sqrt(t)
    if right == "call":
        return s * _n(d1) - k * math.exp(-r * t) * _n(d2)
    return k * math.exp(-r * t) * _n(-d2) - s * _n(-d1)


def bs_price(spot: Decimal, strike: Decimal, years: Decimal, rate: Decimal, vol: Decimal,
             right: str) -> Decimal:
    s, k, t, v = _check(spot, strike, years, vol)
    if t == 0:
        return intrinsic(right, Decimal(strike), Decimal(spot))
    return _d(_price(s, k, t, float(rate), v, right))


def bs_greeks(spot: Decimal, strike: Decimal, years: Decimal, rate: Decimal, vol: Decimal,
              right: str) -> Greeks:
    s, k, t, v = _check(spot, strike, years, vol)
    r = float(rate)
    if t == 0 or v == 0:
        itm = (s > k) if right == "call" else (s < k)
        delta = (1.0 if right == "call" else -1.0) if itm else 0.0
        return Greeks(bs_price(spot, strike, years, rate, vol, right), _d(delta),
                      Decimal(0), Decimal(0), Decimal(0), Decimal(0))
    sq = math.sqrt(t)
    d1 = (math.log(s / k) + (r + v * v / 2) * t) / (v * sq)
    d2 = d1 - v * sq
    disc = math.exp(-r * t)
    gamma = _pdf(d1) / (s * v * sq)
    vega = s * _pdf(d1) * sq / 100
    if right == "call":
        delta = _n(d1)
        theta = (-s * _pdf(d1) * v / (2 * sq) - r * k * disc * _n(d2)) / 365
        rho = k * t * disc * _n(d2) / 100
    else:
        delta = _n(d1) - 1
        theta = (-s * _pdf(d1) * v / (2 * sq) + r * k * disc * _n(-d2)) / 365
        rho = -k * t * disc * _n(-d2) / 100
    return Greeks(_d(_price(s, k, t, r, v, right)), _d(delta), _d(gamma), _d(theta),
                  _d(vega), _d(rho))


def implied_vol(price: Decimal, spot: Decimal, strike: Decimal, years: Decimal, rate: Decimal,
                right: str) -> Decimal | None:
    """Bisection between 0.01 % and 500 %; None when no volatility in that range gives
    `price` (below the no-arbitrage floor, above the spot, expired)."""
    s, k, t, _ = _check(spot, strike, years, 0)
    p, r = float(price), float(rate)
    if t == 0 or p <= 0:
        return None
    lo, hi = IV_LOW, IV_HIGH
    if not _price(s, k, t, r, lo, right) <= p <= _price(s, k, t, r, hi, right):
        return None
    for _ in range(IV_ITERATIONS):
        mid = (lo + hi) / 2
        if _price(s, k, t, r, mid, right) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-7:
            break
    return _d((lo + hi) / 2)
