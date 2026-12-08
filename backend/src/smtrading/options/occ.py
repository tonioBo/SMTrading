"""OCC option symbols, contracts ↔ share-equivalents, price ticks (spec opzioni §3). Pure.

Canonical symbol = the compact OCC form Alpaca uses: root (1-6 characters, digits allowed
for adjusted contracts like `AAPL1`) + `YYMMDD` + `C|P` + strike × 1000 on 8 digits.
`AAPL250117C00150000` = AAPL call, expiry 17/01/2025, strike 150. The root is not always
the underlying: the underlying comes from Alpaca's contract (`options.contracts`).

Quantities are share-equivalents: 1 contract = qty `OPTION_MULTIPLIER` (100).
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

from smtrading.common.errors import ErrorCode, SMTError

OPTION_MULTIPLIER = 100
_OCC = re.compile(r"^([A-Z][A-Z0-9]{0,5})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")
_ALWAYS_PENNY = frozenset({"SPY", "QQQ", "IWM"})
_PENNY_BREAK = Decimal(3)

Right = Literal["call", "put"]


@dataclass(frozen=True)
class OccSymbol:
    root: str
    expiry: date
    right: Right
    strike: Decimal


def _match(symbol: str) -> OccSymbol | None:
    if not isinstance(symbol, str):
        return None
    m = _OCC.match(symbol.strip().upper())
    if m is None:
        return None
    root, yy, mm, dd, cp, strike = m.groups()
    try:
        expiry = date(2000 + int(yy), int(mm), int(dd))
    except ValueError:
        return None
    k = Decimal(int(strike)) / 1000
    if k <= 0:
        return None
    k = k.to_integral() if k == k.to_integral() else k.normalize()
    return OccSymbol(root, expiry, "call" if cp == "C" else "put", k)


def is_occ(symbol: str) -> bool:
    return _match(symbol) is not None


def parse_occ(symbol: str) -> OccSymbol:
    o = _match(symbol)
    if o is None:
        raise SMTError(ErrorCode.INVALID_SYMBOL, f"simbolo di opzione non valido: {symbol}",
                       {"symbol": symbol})
    return o


def format_occ(o: OccSymbol) -> str:
    milli = int((o.strike * 1000).to_integral_value())
    return (f"{o.root}{o.expiry:%y%m%d}{'C' if o.right == 'call' else 'P'}{milli:08d}")


def contracts(qty: Decimal) -> int:
    """Share-equivalents → whole contracts; a qty that is not a multiple of 100 raises."""
    n, rest = divmod(Decimal(qty), OPTION_MULTIPLIER)
    if rest != 0:
        raise ValueError(f"quantità {qty} non multipla di {OPTION_MULTIPLIER}")
    return int(n)


def qty_of(n: int) -> Decimal:
    return Decimal(n) * OPTION_MULTIPLIER


def _it_number(d: Decimal) -> str:
    s = format(d.normalize(), "f") if d != d.to_integral() else str(int(d))
    return s.replace(".", ",")


def option_name(o: OccSymbol, underlying: str) -> str:
    """Italian display name: «AAPL call 150 · 17/01/2025»."""
    return f"{underlying} {o.right} {_it_number(o.strike)} · {o.expiry:%d/%m/%Y}"


def option_tick(price: Decimal, *, penny: bool, root: str) -> Decimal:
    """The valid price increment: penny program 0.01 below 3 $ and 0.05 from 3 $ (SPY, QQQ,
    IWM 0.01 always); otherwise 0.05 below 3 $ and 0.10 from 3 $."""
    if root.upper() in _ALWAYS_PENNY:
        return Decimal("0.01")
    if penny:
        return Decimal("0.01") if price < _PENNY_BREAK else Decimal("0.05")
    return Decimal("0.05") if price < _PENNY_BREAK else Decimal("0.10")


def round_option_limit(price: Decimal, side: str, tick: Decimal) -> Decimal:
    """A buy limit rounded down, a sell limit up: never worse than asked."""
    steps = (price / tick).to_integral_value(
        rounding=ROUND_FLOOR if str(side) == "buy" else ROUND_CEILING)
    return (steps * tick).quantize(tick)
