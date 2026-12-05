"""Precomputed signals («lab»): the simulators take a strategy's signals from outside
(the cage of the Laboratorio) instead of computing them from a built-in type."""

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.backtest import strategies
from smtrading.backtest.engine import run_backtest
from smtrading.backtest.portfolio import run_portfolio_backtest
from smtrading.backtest.runner import zero_fee_rule
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata.types import Bar


def walk(n=400, seed=7):
    rnd = random.Random(seed)
    p, out = 100.0, []
    for i in range(n):
        o = p
        p = max(1.0, p * (1 + rnd.gauss(0.0002, 0.015)))
        h = max(o, p) * (1 + abs(rnd.gauss(0, 0.004)))
        lo = min(o, p) * (1 - abs(rnd.gauss(0, 0.004)))
        out.append(Bar(T0 + timedelta(days=i), D(str(round(o, 4))), D(str(round(h, 4))),
                       D(str(round(lo, 4))), D(str(round(p, 4))), D(rnd.randint(1000, 5000))))
    return out

D = Decimal
T0 = datetime(2024, 1, 1, tzinfo=UTC)


def run(bars, strategy, params, **kw):
    return run_backtest({"X": bars}, strategy, params, initial_cash=D(10000),
                        fee_rule=zero_fee_rule(), slippage_bps=5, lot_by_symbol={}, **kw)


def ohlc(rows):
    return [Bar(T0 + timedelta(days=i), D(str(o)), D(str(h)), D(str(lo)), D(str(c)), D(1))
            for i, (o, h, lo, c) in enumerate(rows)]


def test_precomputed_signals_match_builtin_type():
    bars = walk()
    sig = strategies.signals(bars, "rsi_reversion", strategies.validate_params("rsi_reversion", {}))
    a = run(bars, "rsi_reversion", {})
    b = run(bars, "lab", {}, signals={"X": sig})
    assert a["trades"] and a["trades"] == b["trades"]
    assert a["metrics"] == b["metrics"]


def test_precomputed_length_must_match_bars():
    with pytest.raises(SMTError) as e:
        run(walk(), "lab", {}, signals={"X": ["hold"] * 3})
    assert e.value.code == ErrorCode.INVALID_ORDER


def test_precomputed_needs_every_symbol():
    with pytest.raises(SMTError) as e:
        run(walk(), "lab", {}, signals={})
    assert e.value.code == ErrorCode.INVALID_ORDER


def test_lab_only_with_signals_and_only_stop_pct():
    with pytest.raises(SMTError):
        run(walk(), "lab", {})
    with pytest.raises(SMTError):
        run(walk(), "lab", {"period": 3}, signals={"X": ["hold"] * 400})
    with pytest.raises(SMTError):
        run(walk(), "lab", {"stop_pct": 80}, signals={"X": ["hold"] * 400})


def test_lab_stop_pct_exits_intrabar():
    bars = ohlc([(100, 100, 100, 100), (100, 101, 99, 100), (99, 100, 94, 96),
                 (96, 97, 95, 96)])
    out = run_backtest({"X": bars}, "lab", {"stop_pct": 5}, signals={"X": ["buy", "hold", "hold", "hold"]},
                       initial_cash=D(1000), fee_rule=zero_fee_rule(), slippage_bps=0,
                       lot_by_symbol={})
    (t,) = out["trades"]
    assert t["entry_price"] == D(100) and t["exit_price"] == D(95)
    assert t["exit"] == "stop" and t["exit_ts"] == bars[2].ts


def test_lab_stop_gap_below_exits_at_open():
    bars = ohlc([(100, 100, 100, 100), (100, 100, 100, 100), (90, 91, 89, 90)])
    out = run_backtest({"X": bars}, "lab", {"stop_pct": 5}, signals={"X": ["buy", "hold", "hold"]},
                       initial_cash=D(1000), fee_rule=zero_fee_rule(), slippage_bps=0,
                       lot_by_symbol={})
    assert out["trades"][0]["exit_price"] == D(90)


def test_portfolio_lab_sleeve_without_fixed_stop():
    # a 10 % dip would hit the default 5 % stop of the sizing; the lab sleeve has none
    bars = ohlc([(100, 100, 100, 100), (100, 100, 100, 100), (100, 100, 89, 95),
                 (95, 96, 94, 96), (96, 97, 95, 97)])
    sig = ["buy", "hold", "hold", "sell", "hold"]
    out = run_portfolio_backtest(
        {"X": bars}, [{"strategy": "lab", "signals": {"X": sig}, "symbols": ["X"]}],
        initial_cash=D(10000), fee_rule=zero_fee_rule(), slippage_bps=0, lot_by_symbol={})
    (t,) = out["trades"]
    assert t["exit"] == "signal" and t["exit_ts"] == bars[4].ts


def test_portfolio_lab_sleeve_own_stop():
    bars = ohlc([(100, 100, 100, 100), (100, 100, 100, 100), (100, 100, 89, 95),
                 (95, 96, 94, 96)])
    out = run_portfolio_backtest(
        {"X": bars}, [{"strategy": "lab", "signals": {"X": ["buy", "hold", "hold", "hold"]},
                       "symbols": ["X"], "stop_pct": 8}],
        initial_cash=D(10000), fee_rule=zero_fee_rule(), slippage_bps=0, lot_by_symbol={})
    (t,) = out["trades"]
    assert t["exit"] == "stop" and t["exit_price"] == D(92)
