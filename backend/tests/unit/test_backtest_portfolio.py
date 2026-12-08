"""Portfolio backtest (backtest.portfolio): shared capital, sizing at the stop, max
positions / weight, stops, the daily-loss breaker, contribution and correlation."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.backtest.portfolio import (
    run_portfolio_backtest,
    validate_sizing,
    validate_sleeves,
)
from smtrading.backtest.runner import zero_fee_rule
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata.types import Bar

D = Decimal
T0 = datetime(2024, 1, 1, tzinfo=UTC)


def bars(rows) -> list[Bar]:
    """rows: closes, or (open, high, low, close) tuples; one bar a day."""
    out = []
    for i, r in enumerate(rows):
        o, h, lo, c = (r, r, r, r) if not isinstance(r, tuple) else r
        out.append(Bar(ts=T0 + timedelta(days=i), open=D(str(o)), high=D(str(h)),
                       low=D(str(lo)), close=D(str(c)), volume=D(1)))
    return out


def run(data, sleeves, **kw):
    args = {"initial_cash": D(10000), "fee_rule": zero_fee_rule(), "slippage_bps": 0,
            "lot_by_symbol": {}, **kw}
    return run_portfolio_backtest(data, sleeves, **args)


BH = "buy_and_hold"


def test_size_is_the_risk_at_the_stop_capped_by_the_weight():
    data = {"A": bars([100] * 5)}
    # 1% of 10000 at a 5% stop = 2000 notional (20 shares); weight cap 20% = 2000
    out = run(data, [{"strategy": BH, "symbols": ["A"]}],
              sizing={"risk_pct": 1, "stop_pct": 5, "max_weight_pct": 50})
    assert out["equity"][-1]["equity"] == D(10000)
    assert out["metrics"]["exposure_pct"] == D("20.0000")
    capped = run(data, [{"strategy": BH, "symbols": ["A"]}],
                 sizing={"risk_pct": 1, "stop_pct": 5, "max_weight_pct": 10})
    assert capped["metrics"]["exposure_pct"] == D("10.0000")


def test_max_positions_refuses_further_entries():
    data = {s: bars([100] * 4) for s in "ABC"}
    out = run(data, [{"strategy": BH, "symbols": ["A", "B", "C"]}],
              sizing={"max_positions": 2})
    assert out["metrics"]["refused_max_positions"] == 1
    assert out["metrics"]["exposure_pct"] == D("40.0000")  # 2 x 20%


def test_stop_exits_at_the_stop_or_at_a_gap_open():
    data = {"A": bars([100, 100, (99, 99, 94, 96), 96]),  # trades through the 95 stop
            "B": bars([100, 100, (90, 91, 89, 90), 90])}  # opens under it: exits at 90
    out = run(data, [{"strategy": BH, "symbols": ["A", "B"]}],
              sizing={"risk_pct": 1, "stop_pct": 5})
    by = {t["symbol"]: t for t in out["trades"]}
    assert by["A"]["exit"] == by["B"]["exit"] == "stop"
    assert by["A"]["exit_price"] == D(95) and by["B"]["exit_price"] == D(90)
    assert out["metrics"]["stops"] == 2
    assert by["A"]["pnl"] == 20 * D(-5) and by["B"]["pnl"] == 20 * D(-10)


def test_daily_loss_breaker_blocks_the_next_entries():
    # A is bought on day 0 and falls 30% on day 1 (no stop: stop_pct 50); the breaker
    # (2% of the day's starting equity) trips at day 1's close; B's breakout entry for
    # day 2's open is refused
    a = bars([100, (100, 100, 70, 70), 70, 70, 70])
    b = bars([10, 10, 10, 10, 10])
    sleeves = [{"strategy": BH, "symbols": ["A"]},
               {"strategy": "breakout", "params": {"lookback": 1, "exit_lookback": 1},
                "symbols": ["B"]}]
    b_up = bars([10, 11, 12, 13, 14])
    out = run({"A": a, "B": b_up}, sleeves, sizing={"stop_pct": 50, "risk_pct": 5},
              max_daily_loss_pct=D(2))
    assert out["metrics"]["breaker_trips"] == 1
    assert out["breaker_events"][0]["ts"] == a[1].ts
    assert out["metrics"]["refused_breaker"] == 1  # day 2's entry
    entries = [t["entry_ts"] for t in out["trades"] if t["symbol"] == "B"]
    assert a[2].ts not in entries
    off = run({"A": a, "B": b_up}, sleeves, sizing={"stop_pct": 50, "risk_pct": 5})
    assert off["metrics"]["breaker_trips"] == 0 and off["metrics"]["refused_breaker"] == 0
    eur = run({"A": a, "B": b}, sleeves, sizing={"stop_pct": 50, "risk_pct": 5},
              max_daily_loss_eur=D(100))
    assert eur["metrics"]["breaker_trips"] == 1


def test_contribution_and_correlation():
    up = bars([100 + i for i in range(10)])
    data = {"A": up, "B": up}
    out = run(data, [{"strategy": BH, "symbols": ["A"]}, {"strategy": BH, "symbols": ["B"]}])
    c1, c2 = out["contribution"]
    assert c1["pnl"] == c2["pnl"] == D(20 * 9)  # 20 shares, +9
    total = out["equity"][-1]["equity"] - 10000
    assert c1["pnl"] + c2["pnl"] == total
    assert c1["contribution_pct"] == D("1.8000")
    assert out["correlation"]["labels"] == ["1:buy_and_hold", "2:buy_and_hold"]
    assert out["correlation"]["matrix"][0][1] == 1  # the same daily returns
    wavy = bars([100, 103, 101, 106, 102, 108, 104, 110])
    other = bars([100, 97, 99, 94, 98, 92, 96, 90])
    out = run({"A": wavy, "B": other},
              [{"strategy": BH, "symbols": ["A"]}, {"strategy": BH, "symbols": ["B"]}],
              sizing={"stop_pct": 50, "risk_pct": 5})
    m = out["correlation"]["matrix"]
    assert m[0][0] == 1 and m[0][1] == m[1][0] and m[0][1] < D("-0.9")


def test_drawdown_curve_and_determinism():
    data = {"A": bars([100, 110, 99, 120])}
    out = run(data, [{"strategy": BH, "symbols": ["A"]}], sizing={"max_weight_pct": 100,
                                                                   "risk_pct": 5})
    dd = [p["drawdown_pct"] for p in out["equity"]]
    assert dd[0] == 0 and dd[2] > 0 and dd[3] == 0
    assert out == run(data, [{"strategy": BH, "symbols": ["A"]}],
                      sizing={"max_weight_pct": 100, "risk_pct": 5})


def test_insufficient_data_is_a_warning():
    out = run({"A": bars([100] * 3)},
              [{"strategy": "sma_cross", "symbols": ["A"]}])
    assert out["warnings"][0] == "insufficient_data:1:A" and out["trades"] == []


@pytest.mark.parametrize("sleeves, code", [
    ([], ErrorCode.INVALID_ORDER),
    ([{"strategy": BH}], ErrorCode.INVALID_ORDER),
    ([{"strategy": "nope", "symbols": ["A"]}], ErrorCode.INVALID_ORDER),
    ([{"strategy": BH, "symbols": ["A"], "extra": 1}], ErrorCode.INVALID_ORDER),
])
def test_sleeve_limits(sleeves, code):
    with pytest.raises(SMTError) as e:
        validate_sleeves(sleeves)
    assert e.value.code == code


def test_no_cap_on_sleeves_or_symbols():
    """03/12/2026 (owner decision): no cap on sleeves, symbols or pairs."""
    many = [{"strategy": BH, "symbols": [f"S{i}" for i in range(150)]}] * 8
    assert len(validate_sleeves(many)) == 8


@pytest.mark.parametrize("sizing", [
    {"risk_pct": 0}, {"risk_pct": 6}, {"stop_pct": 0.1}, {"max_positions": 0},
    {"max_positions": 1.5}, {"risk_eur": 0},
    {"max_total_risk_pct": 0}, {"min_position_eur": -1}, {"max_cost_pct": 101}, {"max_weight_pct": 101}, {"x": 1},
    {"risk_pct": True}, "big",
])
def test_sizing_limits(sizing):
    with pytest.raises(SMTError) as e:
        validate_sizing(sizing)
    assert e.value.code == ErrorCode.INVALID_ORDER


def test_sizing_defaults():
    assert validate_sizing(None) == {
        "risk_pct": D(1), "risk_eur": None, "stop_pct": D(5), "max_positions": None,
        "max_weight_pct": D(20), "max_total_risk_pct": None, "min_position_eur": None,
        "max_cost_pct": D(1)}
    assert validate_sizing({"max_positions": None})["max_positions"] is None


def test_100_symbols_are_accepted():
    """Owner decision of 02/12: candidatures of up to 100 symbols."""
    syms = [f"S{i}" for i in range(100)]
    assert len(validate_sleeves([{"strategy": BH, "symbols": syms}])[0]["symbols"]) == 100


def test_no_fixed_number_of_positions_by_default():
    """Without max_positions the number of positions emerges from the risk budget:
    12 entries of 1% risk at a 5% stop (20% notional each) take what the cash allows."""
    data = {f"S{i}": bars([100] * 4) for i in range(12)}
    out = run(data, [{"strategy": BH, "symbols": sorted(data)}],
              sizing={"max_weight_pct": 5})
    assert out["metrics"]["refused_max_positions"] == 0
    assert out["metrics"]["exposure_pct"] == D("60.0000")  # 12 x 5%


def test_total_risk_budget_caps_the_risk_at_the_stops():
    # 1% risk each at a 5% stop, total risk capped at 2.5%: two full entries (2%) and a
    # third reduced to the 0.5% left; the fourth finds nothing left
    data = {s: bars([100] * 4) for s in "ABCD"}
    out = run(data, [{"strategy": BH, "symbols": ["A", "B", "C", "D"]}],
              sizing={"max_total_risk_pct": D("2.5")})
    assert out["metrics"]["refused_risk_budget"] == 1
    assert out["metrics"]["exposure_pct"] == D("50.0000")  # 20 + 20 + 10
    assert out["sizing"]["max_total_risk_pct"] == D("2.5")


def test_risk_eur_is_the_lower_of_the_two():
    data = {"A": bars([100] * 4)}
    out = run(data, [{"strategy": BH, "symbols": ["A"]}], sizing={"risk_eur": 50})
    assert out["metrics"]["exposure_pct"] == D("10.0000")  # 50 / 5% = 1000 notional


def test_minimum_position_and_cost_aware_refusal():
    from dataclasses import replace

    data = {"A": bars([100] * 4)}
    small = run(data, [{"strategy": BH, "symbols": ["A"]}],
                sizing={"min_position_eur": 5000})
    assert small["metrics"]["refused_min_size"] == 1 and small["trades"] == []
    # a 15 fixed fee each way on a 2000 notional: 1.5% round trip, over the 1% default
    costly = replace(zero_fee_rule(), fixed=D(15))
    out = run(data, [{"strategy": BH, "symbols": ["A"]}], fee_rule=costly)
    assert out["metrics"]["refused_min_size"] == 1
    ok = run(data, [{"strategy": BH, "symbols": ["A"]}], fee_rule=costly,
             sizing={"max_cost_pct": 2})
    assert ok["metrics"]["refused_min_size"] == 0


def test_flat_sleeve_has_no_correlation():
    out = run({"A": bars([100] * 6), "B": bars([100, 101, 99, 102, 98, 103])},
              [{"strategy": BH, "symbols": ["A"]}, {"strategy": BH, "symbols": ["B"]}])
    assert out["correlation"]["matrix"][0][1] is None


def _lab_sleeve_after_a_loss():
    """A lab sleeve on 4000 (the lab's cash) with the «Default globale» fee on a USD stock
    (1 EUR ~ 1.09 USD fixed + 0.10% + 0.25% fx): bought at 10 (790 notional, 20% of the
    equity), sold at 5 (about -10% of the equity), then a buy signal again."""
    from dataclasses import replace

    fee = replace(zero_fee_rule(), fixed=D("1.09"), pct=D("0.35"))
    data = {"A": bars([10, 10, 5, 5, 5, 5])}
    sigs = {"A": ["buy", "hold", "sell", "buy", "sell", "hold"]}
    sleeve = [{"strategy": "lab", "signals": sigs, "symbols": ["A"]}]
    return data, sleeve, {"initial_cash": D(4000), "fee_rule": fee}


def test_default_cost_check_traps_a_small_sleeve_after_a_loss_and_warns():
    data, sleeve, kw = _lab_sleeve_after_a_loss()
    out = run(data, sleeve, **kw)
    assert len(out["trades"]) == 1  # the second buy is refused: 2 x 3.59 > 1% of 715
    assert out["metrics"]["refused_min_size"] == 1
    assert "refused_entries:min_size:1" in out["warnings"]
    last_entry = out["trades"][0]["entry_ts"].date().isoformat()
    assert f"no_entries_after:{last_entry}:refused:1" in out["warnings"]


def test_lab_sizing_keeps_trading_after_a_loss():
    from smtrading.lab.runner import LAB_SIZING

    data, sleeve, kw = _lab_sleeve_after_a_loss()
    out = run(data, sleeve, sizing=LAB_SIZING, **kw)
    assert out["sizing"]["max_cost_pct"] == D(100)
    assert out["sizing"]["stop_pct"] == D(5)  # the rest of the sizing as by default
    assert out["metrics"]["refused_min_size"] == 0
    assert [t["entry_price"] for t in out["trades"]] == [D(10), D(5)]
    assert all(t["fees"] > 0 for t in out["trades"])  # fees still charged
    assert not [w for w in out["warnings"] if w.startswith(("refused_entries",
                                                             "no_entries_after"))]


def test_no_refusal_no_warning():
    out = run({"A": bars([100] * 4)}, [{"strategy": BH, "symbols": ["A"]}])
    assert not [w for w in out["warnings"] if w.startswith(("refused_entries",
                                                             "no_entries_after"))]
