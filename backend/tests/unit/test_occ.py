"""OCC option symbols and price ticks (spec opzioni §3)."""

from datetime import date
from decimal import Decimal

import pytest

from smtrading.common.errors import SMTError
from smtrading.options.occ import (
    OPTION_MULTIPLIER,
    OccSymbol,
    contracts,
    format_occ,
    is_occ,
    option_name,
    option_tick,
    parse_occ,
    qty_of,
    round_option_limit,
)

D = Decimal


def test_parse_real_symbols():
    a = parse_occ("AAPL250117C00150000")
    assert a == OccSymbol("AAPL", date(2025, 1, 17), "call", D(150))
    s = parse_occ("SPY241220P00450500")
    assert s.right == "put" and s.strike == D("450.5") and s.expiry == date(2024, 12, 20)
    b = parse_occ("BRKB261218C00500000")
    assert b.root == "BRKB" and b.strike == D(500)
    adj = parse_occ("AAPL1261218C00100000")  # an adjusted contract: digit in the root
    assert adj.root == "AAPL1"
    assert parse_occ("aapl250117c00150000").root == "AAPL"  # case folded
    assert parse_occ("X250117P00000500").strike == D("0.5")


def test_round_trip():
    for sym in ("AAPL250117C00150000", "SPY241220P00450500", "BRKB261218C00500000",
                "AAPL1261218C00100000", "X250117P00000500"):
        assert format_occ(parse_occ(sym)) == sym
    o = OccSymbol("QQQ", date(2026, 3, 20), "put", D("412.25"))
    assert parse_occ(format_occ(o)) == o


@pytest.mark.parametrize("bad", [
    "", "AAPL", "AAPL250117X00150000", "AAPL251317C00150000", "AAPL250117C0015000",
    "TOOLONGROOT250117C00150000", "AAPL250117C001500000", "250117C00150000",
    "AAPL250230C00150000", "AAPL 250117C00150000", "AAPL250117C00000000",
])
def test_rejects_bad_shapes(bad):
    assert not is_occ(bad)
    with pytest.raises(SMTError):
        parse_occ(bad)


def test_is_occ_true_and_stock_symbols_false():
    assert is_occ("AAPL250117C00150000")
    for s in ("AAPL", "BRK.B", "ENI.MI", "BTC-USD", "EURUSD"):
        assert not is_occ(s)


def test_contracts_and_qty():
    assert OPTION_MULTIPLIER == 100
    assert contracts(D(200)) == 2 and qty_of(3) == D(300)
    with pytest.raises(ValueError):
        contracts(D(150))


def test_option_name():
    o = parse_occ("AAPL250117C00150000")
    assert option_name(o, "AAPL") == "AAPL call 150 · 17/01/2025"
    assert option_name(parse_occ("SPY241220P00450500"), "SPY") == "SPY put 450,5 · 20/12/2024"


def test_option_tick_table():
    assert option_tick(D("2.99"), penny=True, root="AAPL") == D("0.01")
    assert option_tick(D("3.00"), penny=True, root="AAPL") == D("0.05")
    assert option_tick(D("2.99"), penny=False, root="XYZ") == D("0.05")
    assert option_tick(D("3.00"), penny=False, root="XYZ") == D("0.10")
    for root in ("SPY", "QQQ", "IWM"):
        assert option_tick(D("12.00"), penny=False, root=root) == D("0.01")


def test_limit_rounding_never_worse():
    assert round_option_limit(D("3.47"), "buy", D("0.05")) == D("3.45")
    assert round_option_limit(D("3.47"), "sell", D("0.05")) == D("3.50")
    assert round_option_limit(D("3.45"), "buy", D("0.05")) == D("3.45")
    assert round_option_limit(D("1.234"), "sell", D("0.01")) == D("1.24")
