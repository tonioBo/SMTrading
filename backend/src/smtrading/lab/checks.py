"""The checks every lab run passes before its signals are simulated:

- look-ahead: the code runs on the full data and on data cut at N days (at least 12, at least
  one per calendar year, chosen at random but reproducibly from the code's SHA-256); the signal
  of every day up to a cut must be the same in both runs;
- determinism: a second run on the same full data must give the same signals."""

import random
from dataclasses import dataclass
from datetime import date
from typing import Literal

MIN_CUTS = 12
CUT_PREFIX = "cut-"

Reason = Literal["sbirciata", "non_deterministico", "errore"]


def cutoffs(trading_days: list[date], seed_hex: str) -> list[date]:
    """The cut days: never the last day (that is the full run)."""
    days = sorted(set(trading_days))[:-1]
    if len(days) <= MIN_CUTS:
        return days
    rnd = random.Random(int(seed_hex[:16], 16))
    chosen: set[date] = set()
    for year in sorted({d.year for d in days}):
        chosen.add(rnd.choice([d for d in days if d.year == year]))
    rest = [d for d in days if d not in chosen]
    rnd.shuffle(rest)
    chosen.update(rest[:max(0, MIN_CUTS - len(chosen))])
    return sorted(chosen)


def run_name(cut: date) -> str:
    return f"{CUT_PREFIX}{cut.isoformat()}"


def _value(sig: dict[str, dict[str, str]], sym: str, day: str) -> str:
    return sig.get(sym, {}).get(day, "hold")


def compare(full: dict[str, dict[str, str]], cut: dict[str, dict[str, str]],
            cutoff: date | None) -> tuple[str, date] | None:
    """First (symbol, day) up to ``cutoff`` (all days when None) where the two differ."""
    limit = None if cutoff is None else cutoff.isoformat()
    worst: tuple[str, str] | None = None
    for sym in sorted(set(full) | set(cut)):
        days = sorted(d for d in set(full.get(sym, {})) | set(cut.get(sym, {}))
                      if limit is None or d <= limit)
        for d in days:
            if _value(full, sym, d) != _value(cut, sym, d):
                if worst is None or (d, sym) < (worst[1], worst[0]):
                    worst = (sym, d)
                break
    return None if worst is None else (worst[0], date.fromisoformat(worst[1]))


def _it(d: date) -> str:
    return d.strftime("%d/%m/%Y")


@dataclass(frozen=True)
class LookaheadVerdict:
    ok: bool
    reason: Reason | None = None
    symbol: str | None = None
    day: date | None = None
    message: str | None = None

    def as_json(self) -> dict:
        return {"ok": self.ok, "reason": self.reason, "symbol": self.symbol,
                "day": None if self.day is None else self.day.isoformat(),
                "message": self.message}


def verdict(results: dict[str, dict]) -> LookaheadVerdict:
    """``results``: the cage's runs by name (``full``, ``again``, ``cut-YYYY-MM-DD``)."""
    for name, r in results.items():
        if r.get("status") != "ok":
            where = ("sui dati completi" if not name.startswith(CUT_PREFIX) else
                     f"sui dati fino al {_it(date.fromisoformat(name[len(CUT_PREFIX):]))}")
            return LookaheadVerdict(False, "errore", message=(
                f"Il codice è andato in errore {where}: {r.get('error') or 'errore sconosciuto'}"))
    full = results["full"]["signals"]
    if "again" in results:
        diff = compare(full, results["again"]["signals"], None)
        if diff is not None:
            return LookaheadVerdict(False, "non_deterministico", diff[0], diff[1], (
                f"Il segnale di {diff[0]} del {_it(diff[1])} cambia fra due esecuzioni sugli "
                "stessi dati: la strategia non è deterministica (caso, ora corrente, ordine "
                "non fissato)."))
    for name in sorted(n for n in results if n.startswith(CUT_PREFIX)):
        cut = date.fromisoformat(name[len(CUT_PREFIX):])
        diff = compare(full, results[name]["signals"], cut)
        if diff is not None:
            return LookaheadVerdict(False, "sbirciata", diff[0], diff[1], (
                f"Il segnale di {diff[0]} del {_it(diff[1])} cambia quando si aggiungono i dati "
                "successivi: la strategia usa informazioni future."))
    return LookaheadVerdict(True)


__all__ = ["LookaheadVerdict", "compare", "cutoffs", "run_name", "verdict"]
