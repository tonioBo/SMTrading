"""The search space of the «Ricerca notturna» (pure).

A family is the recipe (a strategy type, or `combinata`'s entry × exit × filter) × the universe, parameters free
(spec, builder-check 3): every try of a family counts for its Deflated Sharpe, all nights together.

- Messa a punto (`famiglie_messa_a_punto`): around each approved daily strategy of a built-in type (not buy_and_hold,
  not lab), on its own symbols: its first PRIMARI numeric parameters × FATTORI around the parent's values, plus the
  trend filter `sma_filter` ∈ {0, 200}. Key `mp|<type>|<symbols>`.
- Strategie nuove (`famiglie_nuove`): per basket (an active portfolio's symbols, in its currency), every entry piece
  × exit piece × filter (nessuno, trend, volatilita) of `combinata`, each with a small coarse grid (GRIGLIE_ENTRATA,
  GRIGLIE_USCITA, GRIGLIE_FILTRO) and a stop ∈ STOP, a time exit ∈ GIORNI. Key `nuova|<entrata>|<uscita>|<filtro>|<basket>`.
- Suggerite (`famiglia_suggerita`): a family the Sperimentatore (or an admin) asked to try, on its own symbols.

`raffina` gives the second, finer pass around the best point (midpoints with its grid neighbours)."""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from smtrading.backtest import combinata, strategies
from smtrading.common.errors import SMTError

DAILY = "1d"
FATTORI = (Decimal("0.6"), Decimal("0.8"), Decimal(1), Decimal("1.25"), Decimal("1.5"))
PRIMARI = 3
SMA_FILTRO = [0, 200]
_OPTIONAL = frozenset({"sma_filter", "atr_stop", "max_atr_pct", "atr_period"})
_NOT_TUNED = frozenset({"buy_and_hold", "lab", combinata.TYPE})

GRIGLIE_ENTRATA: dict[str, dict[str, list]] = {
    "rsi": {"e_periodo": [2, 5, 14], "e_soglia": [Decimal(10), Decimal(25)]},
    "bollinger": {"e_periodo": [10, 20], "e_soglia": [Decimal("1.5"), Decimal("2.5")]},
    "rottura": {"e_periodo": [10, 20, 55]},
    "ribasso": {"e_periodo": [2, 3, 4]},
    "ibs": {"e_soglia": [Decimal(10), Decimal(25)]},
    "momento": {"e_periodo": [20, 63, 126], "e_soglia": [Decimal(0), Decimal(5)]},
}
GRIGLIE_USCITA: dict[str, dict[str, list]] = {
    "rsi": {"u_periodo": [2, 5], "u_soglia": [Decimal(60), Decimal(75)]},
    "media": {"u_periodo": [5, 10, 20]},
    "minimo": {"u_periodo": [5, 10, 20]},
    "massimo_prec": {},
    "nessuna": {},
}
GRIGLIE_FILTRO: dict[str, dict[str, list]] = {
    "nessuno": {},
    "trend": {"sma_filter": [100, 200]},
    "volatilita": {"max_atr_pct": [Decimal(2), Decimal(4)]},
}
STOP = [Decimal(0), Decimal(6)]
GIORNI = [0, 10]

ETICHETTE = {
    "period": "periodo", "buy_below": "soglia d'entrata", "sell_above": "soglia d'uscita",
    "fast": "media veloce", "slow": "media lenta", "lookback": "giorni del massimo",
    "exit_lookback": "giorni del minimo", "entry": "giorni d'entrata", "exit": "giorni d'uscita",
    "skip": "giorni saltati", "enter_above": "soglia d'entrata", "exit_below": "soglia d'uscita",
    "k": "deviazioni", "exit_k": "deviazioni d'uscita", "signal": "linea del segnale",
    "vol_period": "giorni del volume", "vol_mult": "moltiplicatore del volume", "smooth": "smussatura",
    "days": "giorni in calo", "enter_within": "distanza d'entrata dal massimo",
    "exit_within": "distanza d'uscita dal massimo", "before": "giorni prima della fine del mese",
    "after": "giorno d'uscita del mese", "atr_period": "periodo ATR", "atr_stop": "stop ATR",
    "sma_filter": "filtro trend SMA", "max_atr_pct": "filtro volatilità ATR %",
    "e_periodo": "periodo d'entrata", "e_soglia": "soglia d'entrata", "u_periodo": "periodo d'uscita",
    "u_soglia": "soglia d'uscita", "stop_pct": "stop %", "max_giorni": "giorni massimi",
}


@dataclass(frozen=True)
class Paniere:
    chiave: str
    portafoglio_id: str
    nome: str
    valuta: str
    simboli: tuple[str, ...]


@dataclass(frozen=True)
class Famiglia:
    chiave: str
    tipo: str  # messa_a_punto | nuova | suggerita
    strategia: str
    base: dict
    griglia: dict[str, list]
    simboli: tuple[str, ...]
    valuta: str
    portafoglio_id: str | None
    genitore_ref: str | None
    genitore_params: dict | None
    ricetta: dict = field(default_factory=dict)
    nome: str = ""


def _clean(d: Decimal) -> Decimal:
    return Decimal(format(d.normalize(), "f"))


def _around(strategy: str, name: str, value: Any) -> list:
    out: list = []
    for f in FATTORI:
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            raw: Any = int((Decimal(value) * f).to_integral_value(ROUND_HALF_UP))
        else:
            raw = _clean((Decimal(value) * f).quantize(Decimal("0.01"), ROUND_HALF_UP))
        try:
            v = strategies.normalize_value(strategy, name, raw)
        except SMTError:
            continue
        if v not in out:
            out.append(v)
    return sorted(out)


def _tuning_grid(strategy: str, params: dict) -> dict[str, list]:
    grid: dict[str, list] = {}
    for name, value in params.items():
        if name in _OPTIONAL or isinstance(value, str) or len(grid) >= PRIMARI:
            continue
        values = _around(strategy, name, value)
        if len(values) > 1:
            grid[name] = values
    if "sma_filter" in strategies.allowed_params(strategy):
        grid["sma_filter"] = list(SMA_FILTRO)
    return grid


MAX_CHIAVE = 200  # ricerca_famiglie.chiave


def chiave_limitata(key: str) -> str:
    """`key`, or (over MAX_CHIAVE characters) its first 150 characters and a hash of the whole: a family of many
    symbols still fits the table's key."""
    if len(key) <= MAX_CHIAVE:
        return key
    return f"{key[:150]}…#{hashlib.sha1(key.encode()).hexdigest()[:16]}"


def _symbols(symbols: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(dict.fromkeys(s for s in symbols if isinstance(s, str) and s)))


def famiglie_messa_a_punto(approvate: Iterable[Any]) -> list[Famiglia]:
    out: dict[str, Famiglia] = {}
    for a in approvate:
        if (a.type is None or a.type in _NOT_TUNED or a.type not in strategies.STRATEGIES
                or a.timeframe != DAILY or a.params is None):
            continue
        syms = _symbols(a.symbols)
        if not syms:
            continue
        try:
            parent = strategies.validate_params(
                a.type, {k: v for k, v in a.params.items() if k not in strategies_execution_keys()})
        except SMTError:
            continue
        key = chiave_limitata(f"mp|{a.type}|{','.join(syms)}")
        if key in out:
            continue
        pid = str(a.portfolios[0].id) if getattr(a, "portfolios", None) else None
        out[key] = Famiglia(
            chiave=key, tipo="messa_a_punto", strategia=a.type, base=dict(parent),
            griglia=_tuning_grid(a.type, parent), simboli=syms, valuta="", portafoglio_id=pid,
            genitore_ref=a.ref, genitore_params=dict(parent), ricetta={"strategia": a.type},
            nome=a.name or a.ref)
    return list(out.values())


def strategies_execution_keys() -> frozenset[str]:
    from smtrading.signals.service import EXECUTION_KEYS
    return EXECUTION_KEYS


def _combo(key: str, entrata: str, uscita: str, filtro: str, simboli: tuple[str, ...], valuta: str,
           portafoglio_id: str | None, tipo: str) -> Famiglia:
    grid = {**GRIGLIE_ENTRATA[entrata], **GRIGLIE_USCITA[uscita], **GRIGLIE_FILTRO[filtro],
            "stop_pct": list(STOP), "max_giorni": list(GIORNI)}
    base = {"entrata": entrata, "uscita": uscita}
    if uscita == "nessuna":  # it needs a stop or a time exit: the grid's points without one are refused
        base["max_giorni"] = 10
    name = combinata.descrivi(strategies.validate_params(combinata.TYPE, base))
    return Famiglia(chiave=key, tipo=tipo, strategia=combinata.TYPE, base=base, griglia=grid,
                    simboli=simboli, valuta=valuta, portafoglio_id=portafoglio_id, genitore_ref=None,
                    genitore_params=None, ricetta={"entrata": entrata, "uscita": uscita, "filtro": filtro},
                    nome=name)


def famiglie_nuove(panieri: Iterable[Paniere]) -> list[Famiglia]:
    out = []
    for p in panieri:
        for e in combinata.ENTRATE:
            for u in combinata.USCITE:
                for f in GRIGLIE_FILTRO:
                    out.append(_combo(chiave_limitata(f"nuova|{e}|{u}|{f}|{p.chiave}"), e, u, f, p.simboli, p.valuta,
                                      p.portafoglio_id, "nuova"))
    return out


def famiglia_suggerita(s: dict[str, Any], valuta: str = "") -> Famiglia:
    """A family asked for by the Sperimentatore or an admin: {strategia, simboli, entrata?, uscita?, filtro?}."""
    syms = _symbols(s.get("simboli") or [])
    strategia = s["strategia"]
    if strategia == combinata.TYPE:
        e, u, f = s.get("entrata") or "rsi", s.get("uscita") or "media", s.get("filtro") or "nessuno"
        return _combo(chiave_limitata(f"sug|{e}|{u}|{f}|{','.join(syms)}"), e, u, f, syms, valuta, None, "suggerita")
    base = strategies.validate_params(strategia, {})
    return Famiglia(chiave=chiave_limitata(f"sug|{strategia}|{','.join(syms)}"), tipo="suggerita", strategia=strategia,
                    base=dict(base), griglia=_tuning_grid(strategia, base), simboli=syms, valuta=valuta,
                    portafoglio_id=None, genitore_ref=None, genitore_params=None,
                    ricetta={"strategia": strategia}, nome=strategia)


def _mid(a: Any, b: Any) -> Any:
    if isinstance(a, int) and isinstance(b, int):
        return int((Decimal(a + b) / 2).to_integral_value(ROUND_HALF_UP))
    return _clean((Decimal(a) + Decimal(b)) / 2)


def raffina(griglia: dict[str, list], migliore: dict) -> dict[str, list]:
    """The finer grid around `migliore`: per varying axis, the best value and the midpoints with its neighbours
    (only axes that gain a new value); {} when nothing is new."""
    out: dict[str, list] = {}
    for name, values in griglia.items():
        vals = sorted(values)
        if len(vals) < 2 or name not in migliore or migliore[name] not in vals:
            continue
        i = vals.index(migliore[name])
        new = [migliore[name]]
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                m = _mid(vals[j], vals[i])
                if m not in vals and m not in new:
                    new.append(m)
        if len(new) > 1:
            out[name] = sorted(new)
    return out


def _txt(v: Any) -> str:
    if v in (0, None) or (isinstance(v, Decimal) and v == 0):
        return "nessuno"
    if isinstance(v, Decimal):
        return format(v.normalize(), "f").replace(".", ",")
    return str(v)


def differenze(strategia: str, prima: dict, dopo: dict) -> str:
    """What changes from `prima` to `dopo`, in plain Italian («soglia d'entrata da 30 a 25»)."""
    parts = []
    for name, b in dopo.items():
        a = prima.get(name, 0)
        if a != b:
            parts.append(f"{ETICHETTE.get(name, name)} da {_txt(a)} a {_txt(b)}")
    return ", ".join(parts) if parts else "stessi parametri"


def nome_candidata(f: Famiglia, params: dict) -> str:
    if f.genitore_params is not None:
        return f"{f.nome} · {differenze(f.strategia, f.genitore_params, params)}"
    if f.strategia == combinata.TYPE:
        return combinata.descrivi(strategies.validate_params(combinata.TYPE, params))
    return f"{f.strategia} · {differenze(f.strategia, f.base, params)}"


__all__ = ["ETICHETTE", "Famiglia", "Paniere", "differenze", "famiglia_suggerita", "famiglie_messa_a_punto",
           "famiglie_nuove", "nome_candidata", "raffina"]
