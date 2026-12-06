"""Precomputed signals («lab»): a strategy whose signals come from outside the engine (the
cage of the Laboratorio) instead of a built-in type. Same contract as every type: the signal
of a bar is taken at its close and executed at the next bar's open. The only parameter is an
optional protective stop, ``stop_pct`` (0.5–50 % under the entry price, checked intrabar)."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from smtrading.common.errors import ErrorCode, SMTError

LAB = "lab"
VALUES = frozenset({"buy", "sell", "hold"})
STOP_MIN, STOP_MAX = Decimal("0.5"), Decimal(50)


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def stop_pct(params: Mapping[str, Any] | None, field: str = "params") -> Decimal | None:
    """The optional stop of a lab strategy, as a percentage; any other parameter is refused."""
    params = dict(params or {})
    unknown = set(params) - {"stop_pct"}
    if unknown:
        raise _invalid(field, f"a lab strategy takes only stop_pct, not {sorted(unknown)}")
    v = params.get("stop_pct")
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int | float | str | Decimal):
        raise _invalid(f"{field}.stop_pct", "stop_pct must be a number")
    try:
        d = Decimal(str(v))
    except ArithmeticError:
        raise _invalid(f"{field}.stop_pct", "stop_pct must be a number") from None
    if not d.is_finite() or not STOP_MIN <= d <= STOP_MAX:
        raise _invalid(f"{field}.stop_pct", "stop_pct must be between 0.5 and 50")
    return d


def check(signals: Mapping[str, Sequence[str]] | None, lengths: Mapping[str, int],
          field: str = "signals") -> dict[str, list[str]]:
    """Signals for every symbol, one per bar, each buy, sell or hold."""
    if signals is None:
        raise _invalid(field, "a lab strategy needs its precomputed signals")
    out: dict[str, list[str]] = {}
    for sym, n in lengths.items():
        sig = signals.get(sym)
        if sig is None:
            raise _invalid(f"{field}.{sym}", f"no signals for {sym}")
        if len(sig) != n:
            raise _invalid(f"{field}.{sym}",
                           f"{sym}: {len(sig)} signals for {n} bars")
        bad = next((s for s in sig if s not in VALUES), None)
        if bad is not None:
            raise _invalid(f"{field}.{sym}", f"{sym}: signal {bad!r} is not buy, sell or hold")
        out[sym] = list(sig)
    return out


def stop_hit(low: Decimal, open_: Decimal, stop: Decimal) -> Decimal | None:
    """The exit price when the bar touches the stop: the stop, or the open if it gapped below."""
    if low > stop:
        return None
    return min(open_, stop)


__all__ = ["LAB", "check", "stop_hit", "stop_pct"]
