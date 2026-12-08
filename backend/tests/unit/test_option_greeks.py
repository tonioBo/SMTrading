"""Black-Scholes fallback for missing greeks (spec opzioni §2): only shown, never executed."""

from decimal import Decimal

import pytest

from smtrading.options.greeks import bs_greeks, bs_price, implied_vol

D = Decimal


def test_bs_reference_values():
    # Hull, Options Futures and Other Derivatives: S=42, K=40, r=10%, σ=20%, T=0.5
    # → call 4.76, put 0.81
    call = bs_price(D(42), D(40), D("0.5"), D("0.1"), D("0.2"), "call")
    put = bs_price(D(42), D(40), D("0.5"), D("0.1"), D("0.2"), "put")
    assert abs(call - D("4.76")) < D("0.01") and abs(put - D("0.81")) < D("0.01")
    # at the money, S=K=100, r=5%, σ=20%, T=1 → call 10.45, delta 0.6368
    g = bs_greeks(D(100), D(100), D(1), D("0.05"), D("0.2"), "call")
    assert abs(g.price - D("10.45")) < D("0.01")
    assert abs(g.delta - D("0.6368")) < D("0.001")
    assert g.gamma > 0 and g.vega > 0 and g.theta < 0
    gp = bs_greeks(D(100), D(100), D(1), D("0.05"), D("0.2"), "put")
    assert abs(gp.delta - (g.delta - 1)) < D("0.0001")


def test_put_call_parity():
    import math

    s, k, t, r, v = D(150), D(160), D("0.25"), D("0.04"), D("0.35")
    c, p = bs_price(s, k, t, r, v, "call"), bs_price(s, k, t, r, v, "put")
    parity = s - k * D(str(math.exp(-float(r * t))))
    assert abs((c - p) - parity) < D("0.0001")


def test_implied_vol_round_trip():
    for vol in (D("0.1"), D("0.35"), D("1.2")):
        price = bs_price(D(100), D(110), D("0.4"), D("0.03"), vol, "call")
        got = implied_vol(price, D(100), D(110), D("0.4"), D("0.03"), "call")
        assert got is not None and abs(got - vol) < D("0.001")
    # below the intrinsic value or above the spot: no volatility explains it
    assert implied_vol(D("0.5"), D(120), D(100), D("0.4"), D("0.03"), "call") is None
    assert implied_vol(D(200), D(100), D(110), D("0.4"), D("0.03"), "call") is None


def test_expired_or_degenerate_inputs():
    assert bs_price(D(120), D(100), D(0), D("0.03"), D("0.2"), "call") == D(20)
    assert bs_price(D(80), D(100), D(0), D("0.03"), D("0.2"), "put") == D(20)
    with pytest.raises(ValueError):
        bs_price(D(-1), D(100), D(1), D(0), D("0.2"), "call")
