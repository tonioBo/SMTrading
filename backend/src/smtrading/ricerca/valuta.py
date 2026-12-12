"""One family of the «Ricerca notturna» evaluated with every anti-luck check (pure: no I/O, safe in a process pool).

1. Coarse pass: `research.run_param_sweep` over the family's grid (Sharpe, sorted by the `robust` neighbour median):
   every grid point is one try (a row of `ricerca_prove`).
2. Plateau: the best robust point's neighbour median at least (1 - PLATEAU_TOLLERANZA) of its own Sharpe, which must
   be positive. Then the finer pass (`spazio.raffina`) around it; its best replaces it when more robust and still a
   plateau.
3. Walk-forward (`research.run_walk_forward`) of the family's coarse grid: each window picks its best on the in-sample
   bars only, then trades the out-of-sample ones; the aggregate is the candidate's out-of-sample result. The parent
   (messa a punto) and equal-weight buy-and-hold go through the same windows with their fixed parameters.
4. Deflated Sharpe of the selected point's full-history Sharpe against every try of the family (previous nights'
   `Precedenti` plus tonight's), T = the timeline's bars, skewness and kurtosis from its equity curve (the engine's,
   downsampled to at most 1000 points on very long histories).
5. The checks (`soglie`), in CHECK_ORDER; `motivo` is the first failed one in plain Italian.

A history too short for the windows (or for the strategy) is `insufficiente`: no tries, no verdict."""

import math
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from smtrading.backtest import research, strategies
from smtrading.backtest.engine import run_backtest
from smtrading.common.errors import SMTError
from smtrading.fees.calculator import FeeRuleData
from smtrading.marketdata.types import Bar
from smtrading.ricerca import dsr, soglie
from smtrading.ricerca.spazio import Famiglia, raffina

METRIC = "sharpe"
CHECK_ORDER = ("plateau", "walk_forward", "operazioni", "drawdown", "simboli", "concentrazione",
               "batte_originale", "batte_compra_tieni", "dsr")
MIN_SIMBOLI_CONCENTRAZIONE = 3  # with fewer symbols the share of one is not a meaningful check


@dataclass
class Dati:
    barre: dict[str, list[Bar]]
    commissioni: dict[str, FeeRuleData]
    lotti: dict[str, Decimal]
    slippage_bps: int


@dataclass(frozen=True)
class Precedenti:
    """The family's tries of the previous nights: count, sum and sum of squares of their (annual) Sharpe."""
    n: int
    somma: float
    somma2: float


@dataclass
class Esito:
    chiave: str
    prove: list[dict] = field(default_factory=list)
    n: int = 0
    somma: float = 0.0
    somma2: float = 0.0
    candidato: dict | None = None
    controlli: dict[str, bool | None] = field(default_factory=dict)
    motivo: str | None = None
    insufficiente: bool = False
    combinazioni: int = 0
    secondi: float = 0.0


def _cfg(dati: Dati) -> dict[str, Any]:
    return {"initial_cash": soglie.CAPITALE, "fee_rule": dati.commissioni,
            "slippage_bps": dati.slippage_bps, "lot_by_symbol": dati.lotti}


def _rows(sweep: dict, passo: str) -> list[dict]:
    fixed = sweep.get("fixed_params") or {}
    out = []
    for r in sweep["rows"]:
        out.append({"passo": passo, "params": {**fixed, **r["params"]},
                    "metriche": {**r["metrics"], "robust": r["robust"],
                                 "neighbour_median": r["neighbour_median"]}})
    return out


def _plateau(row: dict) -> bool:
    s = Decimal(str(row["metriche"][METRIC]))
    nm = row["metriche"]["neighbour_median"]
    return s > 0 and nm is not None and Decimal(str(nm)) >= s * (1 - soglie.PLATEAU_TOLLERANZA)


def _it(d: Any, places: int = 1) -> str:
    return f"{float(d):.{places}f}".replace(".", ",")


def _reason(name: str, info: dict[str, Any]) -> str:
    return {
        "plateau": info.get("plateau_txt", "picco isolato: i vicini rendono molto meno"),
        "walk_forward": f"fuori campione positiva solo in {info.get('finestre', '?')} finestre",
        "operazioni": f"solo {info.get('trades')} operazioni fuori campione (minimo {soglie.MIN_OPERAZIONI})",
        "drawdown": f"perdita massima fuori campione {_it(info.get('dd', 0))}% (massimo {soglie.MAX_DRAWDOWN}%)",
        "simboli": f"positiva solo su {info.get('positivi')} simboli su {info.get('n_simboli')}",
        "concentrazione": f"un solo simbolo ({info.get('top')}) fa il {_it(info.get('quota', 0), 0)}% del risultato",
        "batte_originale": "non batte la strategia originale fuori campione",
        "batte_compra_tieni": "non batte il compra-e-tieni fuori campione",
        "dsr": (f"Sharpe corretto per le {info.get('n_prove')} prove della famiglia: "
                f"{_it(info.get('dsr', 0), 2)} (minimo {_it(soglie.MIN_DSR, 2)})"),
    }[name]


def _riscaldamento(f: Famiglia) -> int:
    """The most bars any point of the family's grid needs before its first signal."""
    try:
        combos, _, _ = research.expand_grid(f.strategia, f.base, f.griglia)
    except SMTError:
        return 0
    need = 0
    for c in combos:
        try:
            need = max(need, strategies.min_bars(f.strategia, c))
        except SMTError:
            continue
    return need


def _wf(bars, strategia, params, grid, cfg) -> dict:
    return research.run_walk_forward(bars, strategia, params, grid, windows=soglie.FINESTRE,
                                     is_pct=soglie.IS_PCT, mode="rolling", metric=METRIC, **cfg)


def _returns(equity: list[dict]) -> list[float]:
    vals = [float(p["equity"]) for p in equity]
    return [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals)) if vals[i - 1] > 0]


def valuta_famiglia(f: Famiglia, dati: Dati, prec: Precedenti) -> Esito:
    t0 = time.monotonic()
    out = Esito(chiave=f.chiave)
    bars = {s: dati.barre[s] for s in f.simboli if dati.barre.get(s)}
    timeline = sorted({b.ts for bs in bars.values() for b in bs})
    if not bars or len(timeline) < soglie.MIN_BARRE:
        out.insufficiente, out.motivo = True, "dati insufficienti: storia troppo corta"
        return out
    need = _riscaldamento(f)
    try:
        is_len = research.windows_of(len(timeline), soglie.FINESTRE, soglie.IS_PCT, "rolling")[-1]
        is_len = is_len[1] - is_len[0] + 1
    except SMTError:
        is_len = 0
    if is_len < need:
        out.insufficiente = True
        out.motivo = (f"dati insufficienti: {len(timeline)} barre, ogni finestra ne ha {is_len} per scaldare "
                      f"gli indicatori (ne servono {need})")
        return out
    cfg = _cfg(dati)
    try:
        sweep = research.run_param_sweep(bars, f.strategia, f.base, f.griglia, metric=METRIC, sort="robust",
                                         **cfg)
    except SMTError as e:
        out.insufficiente, out.motivo = True, f"dati insufficienti: {e.message}"
        return out
    out.prove = _rows(sweep, "grossa")
    best = out.prove[0]
    info: dict[str, Any] = {}
    plateau = _plateau(best)
    if plateau:
        fine = raffina(f.griglia, best["params"])
        if fine:
            try:
                refined = _rows(research.run_param_sweep(bars, f.strategia, best["params"], fine,
                                                         metric=METRIC, sort="robust", **cfg), "fine")
            except SMTError:
                refined = []
            out.prove += refined
            if refined and _plateau(refined[0]) and (
                    Decimal(str(refined[0]["metriche"]["robust"])) > Decimal(str(best["metriche"]["robust"]))):
                best = refined[0]
    sharpes = [float(r["metriche"][METRIC]) for r in out.prove]
    out.n, out.somma, out.somma2 = len(sharpes), sum(sharpes), sum(x * x for x in sharpes)
    out.combinazioni = len(out.prove)
    checks: dict[str, bool | None] = {"plateau": plateau}
    if not plateau:
        info["plateau_txt"] = ("nessuna combinazione con Sharpe positivo"
                               if Decimal(str(best["metriche"][METRIC])) <= 0
                               else "picco isolato: i vicini rendono molto meno")
        return _finish(out, checks, info, t0)
    params = best["params"]
    try:
        wf = _wf(bars, f.strategia, params, f.griglia, cfg)
        bh = _wf(bars, "buy_and_hold", {}, {}, cfg)
        parent = (_wf(bars, f.strategia, f.genitore_params, {}, cfg)
                  if f.genitore_params is not None else None)
    except SMTError as e:
        out.insufficiente, out.motivo = True, f"dati insufficienti: {e.message}"
        out.controlli = checks
        out.secondi = time.monotonic() - t0
        return out
    if any("insufficient" in w for w in wf.get("warnings", [])):
        out.insufficiente, out.motivo = True, "dati insufficienti: finestre troppo corte per gli indicatori"
        out.controlli = checks
        out.secondi = time.monotonic() - t0
        return out
    try:  # the candidate's own parameters through the same windows: what would actually be traded
        fixed = _wf(bars, f.strategia, params, {}, cfg)["oos_metrics"]
    except SMTError:
        fixed = None
    oos = wf["oos_metrics"]
    windows = wf["windows"]
    positive = sum(1 for w in windows if Decimal(str(w["oos_metrics"]["total_return_pct"])) > 0)
    info["finestre"] = f"{positive} su {len(windows)}"
    checks["walk_forward"] = positive >= soglie.MIN_FINESTRE_POSITIVE * len(windows)
    info["trades"] = oos["trades"]
    checks["operazioni"] = oos["trades"] >= soglie.MIN_OPERAZIONI
    info["dd"] = oos["max_drawdown_pct"]
    checks["drawdown"] = Decimal(str(oos["max_drawdown_pct"])) <= soglie.MAX_DRAWDOWN
    by = wf["by_symbol"]
    positivi = sum(1 for s in bars if by.get(s, {}).get("pnl", 0) > 0)
    info["positivi"], info["n_simboli"] = positivi, len(bars)
    checks["simboli"] = Decimal(positivi) >= soglie.MIN_SIMBOLI_POSITIVI * len(bars)
    total = sum((v["pnl"] for v in by.values()), Decimal(0))
    if len(bars) >= MIN_SIMBOLI_CONCENTRAZIONE:
        top = max(by.items(), key=lambda kv: kv[1]["pnl"], default=(None, {"pnl": Decimal(0)}))
        share = top[1]["pnl"] / total if total > 0 else Decimal(1)
        info["top"], info["quota"] = top[0], share * 100
        checks["concentrazione"] = total > 0 and share <= soglie.MAX_QUOTA_SIMBOLO
    else:
        checks["concentrazione"] = None
    cand_sh, cand_cagr = Decimal(str(oos["sharpe"])), Decimal(str(oos["cagr_pct"]))
    if parent is not None:
        p_oos = parent["oos_metrics"]
        checks["batte_originale"] = (cand_sh > Decimal(str(p_oos["sharpe"]))
                                     and cand_cagr > Decimal(str(p_oos["cagr_pct"])))
    else:
        checks["batte_originale"] = None
    checks["batte_compra_tieni"] = cand_sh > Decimal(str(bh["oos_metrics"]["sharpe"]))
    # the Deflated Sharpe of the selected point over every try of the family
    full = run_backtest(bars, f.strategia, params, **cfg)
    skew, kurt = dsr.momenti(_returns(full["equity"]))
    n = prec.n + out.n
    var_annual = dsr.varianza(n, prec.somma + out.somma, prec.somma2 + out.somma2)
    sel = float(best["metriche"][METRIC])
    value = dsr.deflated_sharpe(dsr.giornaliero(sel), n, var_annual / dsr.PERIODI_ANNO,
                                len(timeline) - 1, skew, kurt)
    info["n_prove"], info["dsr"] = n, value
    checks["dsr"] = value >= soglie.MIN_DSR
    out.candidato = {
        "params": params, "oos": oos, "sharpe": sel, "dsr": value,
        "finestre_positive": f"{positive}/{len(windows)}",
        "per_simbolo": {s: by.get(s, {"pnl": Decimal(0), "trades": 0}) for s in bars},
        "genitore_oos": parent["oos_metrics"] if parent is not None else None,
        "compra_tieni_oos": bh["oos_metrics"],
        "oos_parametri": fixed,
        "media_operazione": (fixed or oos).get("mean_trade_pnl"),
        "stabilita": wf["stability"],
    }
    return _finish(out, checks, info, t0)


def _finish(out: Esito, checks: dict[str, bool | None], info: dict, t0: float) -> Esito:
    out.controlli = checks
    failed = next((c for c in CHECK_ORDER if checks.get(c) is False), None)
    if failed is not None:
        out.motivo = _reason(failed, info)
        out.candidato = None
    out.secondi = time.monotonic() - t0
    return out


def posizioni(strategia: str, params: dict, barre: list[Bar]) -> list[int]:
    """1 while the strategy holds the symbol on a bar (a signal executes at the next bar's open), else 0."""
    if strategia in strategies.IMMEDIATE:
        return [1] * len(barre)
    sigs = strategies.signals(barre, strategia, params)
    held, out = 0, []
    for i in range(len(barre)):
        if i > 0:
            if sigs[i - 1] == "buy":
                held = 1
            elif sigs[i - 1] == "sell":
                held = 0
        out.append(held)
    return out


def correlazione(a: list[int], b: list[int]) -> float:
    n = min(len(a), len(b))
    if n < 2:
        return 0.0
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va == 0 or vb == 0:
        return 0.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)) / math.sqrt(va * vb)


__all__ = ["CHECK_ORDER", "Dati", "Esito", "Precedenti", "correlazione", "posizioni", "valuta_famiglia"]


def massima_correlazione(a: dict[str, list[int]], b: dict[str, list[int]]) -> float:
    """The correlation of two strategies' positions over their common symbols (the last CORR_BARRE bars of each,
    one after the other); 0 without a common symbol."""
    common = sorted(set(a) & set(b))
    xa: list[int] = []
    xb: list[int] = []
    for s in common:
        n = min(len(a[s]), len(b[s]), soglie.CORR_BARRE)
        if n:
            xa += a[s][-n:]
            xb += b[s][-n:]
    return correlazione(xa, xb) if xa else 0.0
