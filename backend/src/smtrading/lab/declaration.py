"""What a lab strategy declares next to its code (universe, data sets, warm-up, description,
optional stop), and the parsing of the signals the cage returns."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from smtrading.backtest import precomputed
from smtrading.common.errors import ErrorCode, SMTError

SETS = ("bars_1d", "bars_1m", "ticks", "news", "macro", "sentiment", "predictions", "events",
        "fundamentals_daily", "sestante", "notizie_classificate")
MAX_SYMBOLS = 50
MAX_WARMUP = 2000
DESC_MIN, DESC_MAX = 20, 1000
FIELDS = {"universe", "sets", "macro_series", "warmup_days", "description", "stop_pct"}


def _invalid(f: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": f})


@dataclass(frozen=True)
class Declaration:
    universe: list[str]
    description: str
    sets: list[str] = field(default_factory=lambda: ["bars_1d"])
    macro_series: list[str] = field(default_factory=list)
    warmup_days: int = 0
    stop_pct: Decimal | None = None

    def as_json(self) -> dict[str, Any]:
        return {"universe": self.universe, "description": self.description, "sets": self.sets,
                "macro_series": self.macro_series, "warmup_days": self.warmup_days,
                "stop_pct": None if self.stop_pct is None else str(self.stop_pct)}


def _strings(raw: Any, f: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        raise _invalid(f, f"{f}: una lista di testi")
    return [x.strip() for x in raw]


def parse_declaration(raw: Mapping[str, Any]) -> Declaration:
    if not isinstance(raw, Mapping):
        raise _invalid("declaration", "declaration: un oggetto")
    unknown = set(raw) - FIELDS
    if unknown:
        raise _invalid("declaration", f"campi sconosciuti: {sorted(unknown)}")
    universe = list(dict.fromkeys(s.upper() for s in _strings(raw.get("universe"), "universe")))
    if not 1 <= len(universe) <= MAX_SYMBOLS:
        raise _invalid("universe", f"universe: da 1 a {MAX_SYMBOLS} simboli")
    sets = _strings(raw.get("sets"), "sets")
    bad = [s for s in sets if s not in SETS]
    if bad:
        raise _invalid("sets", f"sets: {bad} non esistono; scegli fra {', '.join(SETS)}")
    sets = [s for s in SETS if s == "bars_1d" or s in sets]
    macro = _strings(raw.get("macro_series"), "macro_series")
    if macro and "macro" not in sets:
        raise _invalid("macro_series", "macro_series richiede l'insieme «macro» in sets")
    if "macro" in sets and not macro:
        raise _invalid("macro_series", "con l'insieme «macro» indica le serie in macro_series")
    warm = raw.get("warmup_days", 0)
    if isinstance(warm, bool) or not isinstance(warm, int) or not 0 <= warm <= MAX_WARMUP:
        raise _invalid("warmup_days", f"warmup_days: un intero da 0 a {MAX_WARMUP}")
    desc = raw.get("description")
    if not isinstance(desc, str) or not DESC_MIN <= len(desc.strip()) <= DESC_MAX:
        raise _invalid("description",
                       f"description: in italiano semplice, da {DESC_MIN} a {DESC_MAX} caratteri")
    stop = precomputed.stop_pct({"stop_pct": raw.get("stop_pct")}, "declaration")
    return Declaration(universe=universe, description=desc.strip(), sets=sets,
                       macro_series=list(dict.fromkeys(macro)), warmup_days=warm, stop_pct=stop)


def parse_signals(raw: Mapping[str, Any], bars_days: Mapping[str, Sequence[date]]
                  ) -> dict[str, list[str]]:
    """The cage's {symbol: {"YYYY-MM-DD": value}} as one signal per bar day; a missing day or
    symbol is «hold»; anything else is refused with the symbol and the day."""
    if not isinstance(raw, Mapping):
        raise _invalid("signals", "segnali: un oggetto {simbolo: {giorno: segnale}}")
    unknown = [s for s in raw if s not in bars_days]
    if unknown:
        raise _invalid("signals", f"segnali per simboli fuori dall'universo: {unknown}")
    out: dict[str, list[str]] = {}
    for sym, days in bars_days.items():
        given = raw.get(sym, {})
        if not isinstance(given, Mapping):
            raise _invalid("signals", f"{sym}: i segnali vanno dati giorno per giorno")
        index = {d.isoformat(): i for i, d in enumerate(days)}
        row = ["hold"] * len(days)
        for day, value in given.items():
            if day not in index:
                raise _invalid("signals", f"{sym}: il giorno {day} non è un giorno di borsa "
                                          "delle barre")
            if value not in precomputed.VALUES:
                raise _invalid("signals", f"{sym} {day}: segnale {value!r}, ammessi buy, sell, "
                                          "hold (minuscolo)")
            row[index[day]] = value
        out[sym] = row
    return out


__all__ = ["SETS", "Declaration", "parse_declaration", "parse_signals"]
