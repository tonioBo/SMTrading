"""The `combinata` built-in type (Ricerca notturna, 12/12/2026): one entry piece × one exit piece, an optional
close-based stop and an optional time exit, with the common trend / volatility filters. Long only, one symbol at a
time, signal at the close and execution at the next open like every type (`backtest.strategies`).

Entry (`entrata`, with `e_periodo` and `e_soglia`):
- rsi: RSI(e_periodo) below e_soglia;
- bollinger: close below SMA(e_periodo) - e_soglia standard deviations (e_soglia > 0);
- rottura: close above the highest high of the previous e_periodo bars;
- ribasso: e_periodo closes in a row each lower than the one before;
- ibs: internal bar strength below e_soglia;
- momento: ROC(e_periodo) above e_soglia (percent).
Exit (`uscita`, with `u_periodo` and `u_soglia`):
- rsi: RSI(u_periodo) above u_soglia;
- media: close above SMA(u_periodo);
- minimo: close below the lowest low of the previous u_periodo bars;
- massimo_prec: close above the previous bar's high;
- nessuna: only the stop and / or the time exit (at least one of them is then required).
`stop_pct` (0 = off): sell at the close of a bar closing more than stop_pct % under the entry, taken as the open of
the bar after the buy signal (where the engine fills it, slippage aside). `max_giorni` (0 = off): sell at the close
of the max_giorni-th bar held. `sma_filter` / `max_atr_pct` (common to every type) block an entry.

The signals are a state machine over the bars (flat → buy → held from the next bar → sell): the stop, the time exit
and the filters need to know whether a position is held. While flat, the exit piece's condition still gives "sell"
(ignored by the engine and the twins when nothing is held): a live evaluation whose bar window starts while a
position is already open still sees the piece's exits. The stop and the time exit are known only from the window's
own entries (a limit of a stateful rule evaluated on a window: `MIN_FETCH_BARS` keeps it long)."""

from __future__ import annotations

from decimal import Decimal, localcontext
from typing import Any

from smtrading.marketdata import indicators
from smtrading.marketdata.types import Bar

TYPE = "combinata"
DEFAULTS: dict[str, Any] = {
    "entrata": "rsi", "e_periodo": 14, "e_soglia": Decimal(30),
    "uscita": "media", "u_periodo": 5, "u_soglia": Decimal(70),
    "stop_pct": Decimal(0), "max_giorni": 0,
}
ENTRATE = ("rsi", "bollinger", "rottura", "ribasso", "ibs", "momento")
USCITE = ("rsi", "media", "minimo", "massimo_prec", "nessuna")
CHOICES = {"entrata": ENTRATE, "uscita": USCITE}
KINDS = {"e_soglia": "signed", "u_soglia": "signed", "max_giorni": "int0"}
D100 = Decimal(100)


def check(p: dict[str, Any]) -> str | None:
    if p["uscita"] == "nessuna" and not p["stop_pct"] and not p["max_giorni"]:
        return "uscita nessuna needs stop_pct or max_giorni"
    if p["entrata"] == "bollinger" and p["e_soglia"] <= 0:
        return "e_soglia must be above 0 for bollinger"
    if p["entrata"] in ("rsi", "ibs") and not 0 < p["e_soglia"] < 100:
        return "e_soglia must be between 0 and 100"
    if p["uscita"] == "rsi" and not 0 < p["u_soglia"] < 100:
        return "u_soglia must be between 0 and 100"
    return None


def min_bars(p: dict[str, Any]) -> int:
    return max(p["e_periodo"] + 1, p["u_periodo"] + 1, 2)


def _roc(closes: list[Decimal], n: int) -> list[Decimal | None]:
    out: list[Decimal | None] = []
    with localcontext() as ctx:
        ctx.prec = 34
        for i, c in enumerate(closes):
            base = closes[i - n] if i >= n else None
            out.append(None if base is None or base <= 0 else (c / base - 1) * D100)
    return out


def _atr_pct(bars: list[Bar], period: int) -> list[Decimal | None]:
    out: list[Decimal | None] = []
    with localcontext() as ctx:
        ctx.prec = 34
        for b, a in zip(bars, indicators.atr(bars, period), strict=True):
            out.append(None if a is None or b.close <= 0 else a / b.close * D100)
    return out


def _highest_before(bars: list[Bar], i: int, n: int) -> Decimal | None:
    return max(b.high for b in bars[i - n:i]) if i >= n else None


def _lowest_before(bars: list[Bar], i: int, n: int) -> Decimal | None:
    return min(b.low for b in bars[i - n:i]) if i >= n else None


def entry_values(p: dict, bars: list[Bar]) -> tuple[list[Decimal | None], list[Decimal | None], str]:
    """(value, threshold, direction) per bar of the entry piece."""
    closes = [b.close for b in bars]
    kind, n, s = p["entrata"], p["e_periodo"], p["e_soglia"]
    if kind == "rsi":
        return indicators.rsi(closes, n), [s] * len(bars), "below"
    if kind == "bollinger":
        return list(closes), list(indicators.bollinger(closes, n, s)[2]), "below"
    if kind == "rottura":
        return list(closes), [_highest_before(bars, i, n) for i in range(len(bars))], "above"
    if kind == "ribasso":
        return [Decimal(x) for x in streaks(bars)], [Decimal(n - 1)] * len(bars), "above"
    if kind == "ibs":
        return list(ibs_values(bars)), [s] * len(bars), "below"
    return _roc(closes, n), [s] * len(bars), "above"  # momento


def exit_values(p: dict, bars: list[Bar]) -> tuple[list[Decimal | None], list[Decimal | None], str]:
    closes = [b.close for b in bars]
    kind, n, s = p["uscita"], p["u_periodo"], p["u_soglia"]
    if kind == "rsi":
        return indicators.rsi(closes, n), [s] * len(bars), "above"
    if kind == "media":
        return list(closes), list(indicators.sma(closes, n)), "above"
    if kind == "minimo":
        return list(closes), [_lowest_before(bars, i, n) for i in range(len(bars))], "below"
    if kind == "massimo_prec":
        return list(closes), [None] + [b.high for b in bars[:-1]], "above"
    return [None] * len(bars), [None] * len(bars), "below"  # nessuna


def _fires(v: Decimal | None, t: Decimal | None, direction: str) -> bool:
    if v is None or t is None:
        return False
    return v < t if direction == "below" else v > t


def signals(bars: list[Bar], p: dict) -> list[Signal]:
    n = len(bars)
    ev, et, ed = entry_values(p, bars)
    xv, xt, xd = exit_values(p, bars)
    closes = [b.close for b in bars]
    trend = indicators.sma(closes, p["sma_filter"]) if p.get("sma_filter") else None
    vol = _atr_pct(bars, p["atr_period"]) if p.get("max_atr_pct") else None
    stop = p["stop_pct"]
    max_days = p["max_giorni"]
    out: list[Signal] = ["hold"] * n
    pending: int | None = None
    held_from: int | None = None
    ref = Decimal(0)
    for i, b in enumerate(bars):
        if held_from is None and pending is not None and i == pending + 1:
            held_from, ref, pending = i, b.open, None
        if held_from is not None:
            stopped = bool(stop) and b.close < ref * (1 - stop / D100)
            timed = bool(max_days) and i - held_from + 1 >= max_days
            if _fires(xv[i], xt[i], xd) or stopped or timed:
                out[i] = "sell"
                held_from = None
            continue
        entry_ok = pending is None and _fires(ev[i], et[i], ed)
        if entry_ok and trend is not None:
            entry_ok = trend[i] is not None and b.close > trend[i]
        if entry_ok and vol is not None:
            entry_ok = vol[i] is not None and vol[i] <= p["max_atr_pct"]
        if entry_ok:
            out[i] = "buy"
            pending = i
        elif pending is None and _fires(xv[i], xt[i], xd):
            out[i] = "sell"
    return out


_ENTRY_LABEL = {
    "rsi": lambda p: (f"RSI {p['e_periodo']}", f"Entrata RSI {p['e_periodo']} sotto {_it(p['e_soglia'])}"),
    "bollinger": lambda p: (f"Chiusura / banda bassa {p['e_periodo']} ({_it(p['e_soglia'])} dev.)",
                            f"Entrata chiusura sotto la banda bassa {p['e_periodo']} ({_it(p['e_soglia'])} dev.)"),
    "rottura": lambda p: (f"Chiusura / massimo {p['e_periodo']}",
                          f"Entrata chiusura sopra il massimo di {p['e_periodo']} giorni"),
    "ribasso": lambda p: ("Chiusure in calo di fila", f"Entrata dopo {p['e_periodo']} chiusure in calo"),
    "ibs": lambda p: ("IBS", f"Entrata IBS sotto {_it(p['e_soglia'])}"),
    "momento": lambda p: (f"ROC {p['e_periodo']}",
                          f"Entrata ROC {p['e_periodo']} sopra {_it(p['e_soglia'])}%"),
}
_EXIT_LABEL = {
    "rsi": lambda p: f"RSI {p['u_periodo']} sopra {_it(p['u_soglia'])}",
    "media": lambda p: f"Chiusura sopra media {p['u_periodo']}",
    "minimo": lambda p: f"Chiusura sotto il minimo di {p['u_periodo']} giorni",
    "massimo_prec": lambda p: "Chiusura sopra il massimo del giorno prima",
    "nessuna": lambda p: "Solo stop o giorni massimi",
}


def entry(p: dict, bars: list[Bar]) -> Entry:
    ev, et, ed = entry_values(p, bars)
    return Entry(_ENTRY_LABEL[p["entrata"]](p)[0], ed, ev[-1], et[-1])


def exit_rule(p: dict, bars: list[Bar]) -> Exit:
    xv, xt, xd = exit_values(p, bars)
    return Exit(_EXIT_LABEL[p["uscita"]](p), xd, xv[-1], xt[-1])


def descrivi(p: dict) -> str:
    """The rules in plain Italian (the candidate's description)."""
    parts = [_ENTRY_LABEL[p["entrata"]](p)[1]]
    if p["uscita"] != "nessuna":
        text = _EXIT_LABEL[p["uscita"]](p)
        parts.append("uscita " + text[0].lower() + text[1:])
    if p.get("stop_pct"):
        parts.append(f"stop {_it(p['stop_pct'])}%")
    if p.get("max_giorni"):
        parts.append(f"al massimo {p['max_giorni']} giorni")
    if p.get("sma_filter"):
        parts.append(f"filtro trend SMA {p['sma_filter']}")
    if p.get("max_atr_pct"):
        parts.append(f"filtro volatilità ATR al massimo {_it(p['max_atr_pct'])}%")
    return " · ".join(parts)


__all__ = ["CHOICES", "DEFAULTS", "ENTRATE", "KINDS", "TYPE", "USCITE", "check", "descrivi", "entry",
           "exit_rule", "min_bars", "signals"]


# last: `strategy_types` registers this module when it is imported (either side may be imported first)
from smtrading.backtest.strategy_types import (
    Entry,
    Exit,
    Signal,
    _it,
    ibs_values,
    streaks,
)
