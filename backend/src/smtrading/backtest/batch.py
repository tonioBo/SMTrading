"""Backtests in a batch (`run_backtest_batch`, the Quant's «prove di backtest in blocco»):
many variants in one research run, each a plain backtest of the engine
(`engine.run_backtest`: same signals, costs, execution and no-look-ahead rule as
run_backtest), ranked in one compact table against buy and hold on the same symbols and
period. Pure (no I/O).

Variants come from a parameter grid (`research.expand_grid`) times the symbols (each
symbol on its own with `per_symbol`, else all of them together with the cash split
equally, as run_backtest does), and/or from a list of explicit {strategy, params,
symbols}. Duplicates are dropped. Limits (RISK_LIMIT_EXCEEDED): MAX_VARIANTS variants,
MAX_SYMBOLS distinct symbols and MAX_SYMBOL_RUNS symbol runs (the sum of every variant's
symbols, the work the run does); the research runner keeps them within its timeout and
at most 2 research runs per agent queued or running.

Why a research kind and not N queued backtests: the backtests' queue allows 2 per agent
and runs them one by one with a fetch of the bars each; a batch fetches every symbol's
bars once (the price history database first, through the router) and runs the variants
on them in one thread. Like run_param_sweep, but over any mix of strategies and symbol
sets, with the buy-and-hold comparison; the best MAX_DETAILED variants are also stored
as completed backtests (their ids in the rows) so get_backtest shows their equity curve
and trades.
"""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from smtrading.backtest import research, strategies
from smtrading.backtest.engine import _q, run_backtest
from smtrading.backtest.session_close import SessionClose
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.fees.calculator import FeeRuleData
from smtrading.instruments.service import canonical_symbol
from smtrading.marketdata.types import Bar

MAX_VARIANTS = 200
MAX_SYMBOLS = 100
MAX_SYMBOL_RUNS = 2000
MAX_DETAILED = 10
MAX_TRADES_STORED = 1000
BENCHMARK = "buy_and_hold"


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _symbol_list(v: Any, field: str) -> list[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and x.strip() for x in v):
        raise _invalid(field, f"{field} must be a non-empty list of symbols")
    return list(dict.fromkeys(canonical_symbol(x) for x in v))


def expand(*, strategy: Any, params: Any, grid: Any, symbols: Any, per_symbol: Any,
           variants: Any) -> list[dict]:
    """The variants of a request: grid x symbols, then the explicit ones."""
    if strategy is None and not variants:
        raise _invalid("variants", "give strategy (with grid and symbols) or variants "
                       "[{strategy, params, symbols}]")
    if not isinstance(per_symbol, bool):
        raise _invalid("per_symbol", "per_symbol must be true or false")
    out: list[dict] = []
    default_syms = _symbol_list(symbols, "symbols") if symbols is not None else None
    if strategy is not None:
        if not isinstance(strategy, str):
            raise _invalid("strategy", "strategy must be a string")
        if default_syms is None:
            raise _invalid("symbols", "symbols is required with strategy")
        if params is not None and not isinstance(params, dict):
            raise _invalid("params", "params must be an object")
        combos, _, _ = research.expand_grid(strategy, params, grid or {},
                                            limit=MAX_VARIANTS)
        sets = [[s] for s in default_syms] if per_symbol else [default_syms]
        out += [{"strategy": strategy, "params": c, "symbols": syms}
                for c in combos for syms in sets]
    if variants is not None:
        if not isinstance(variants, list):
            raise _invalid("variants", "variants must be a list of {strategy, params, symbols}")
        for i, v in enumerate(variants):
            if not isinstance(v, dict) or not isinstance(v.get("strategy"), str):
                raise _invalid(f"variants[{i}]", "each variant needs a strategy")
            unknown = set(v) - {"strategy", "params", "symbols"}
            if unknown:
                raise _invalid(f"variants[{i}]", f"unknown variant fields: {sorted(unknown)}")
            syms = v.get("symbols", default_syms)
            if syms is None:
                raise _invalid(f"variants[{i}].symbols",
                               "symbols is required (in the variant or at the top level)")
            out.append({"strategy": v["strategy"], "params": v.get("params"),
                        "symbols": _symbol_list(syms, f"variants[{i}].symbols")})
    return out


def validate_variants(variants: Any) -> list[dict]:
    """Normalised, deduplicated variants within the limits."""
    if not isinstance(variants, list) or not variants:
        raise _invalid("variants", "no variant to run")
    out: list[dict] = []
    seen: set[str] = set()
    for i, v in enumerate(variants):
        try:
            params = strategies.validate_params(v["strategy"], v.get("params"))
        except SMTError as e:
            raise SMTError(e.code, f"variants[{i}]: {e.message}",
                           {**(e.details or {}), "field": f"variants[{i}].params"}) from None
        syms = sorted(_symbol_list(v["symbols"], f"variants[{i}].symbols"))
        key = repr((v["strategy"], sorted(params.items()), syms))
        if key in seen:
            continue
        seen.add(key)
        out.append({"strategy": v["strategy"], "params": params, "symbols": syms})
    if len(out) > MAX_VARIANTS:
        raise SMTError(ErrorCode.RISK_LIMIT_EXCEEDED,
                       f"at most {MAX_VARIANTS} variants (got {len(out)})",
                       {"limit": MAX_VARIANTS, "variants": len(out)})
    distinct = {s for v in out for s in v["symbols"]}
    if len(distinct) > MAX_SYMBOLS:
        raise SMTError(ErrorCode.RISK_LIMIT_EXCEEDED,
                       f"at most {MAX_SYMBOLS} symbols (got {len(distinct)})",
                       {"limit": MAX_SYMBOLS})
    runs = sum(len(v["symbols"]) for v in out)
    if runs > MAX_SYMBOL_RUNS:
        raise SMTError(ErrorCode.RISK_LIMIT_EXCEEDED,
                       f"at most {MAX_SYMBOL_RUNS} symbol runs (variants x their symbols; "
                       f"got {runs}): fewer variants or symbols per call",
                       {"limit": MAX_SYMBOL_RUNS, "symbol_runs": runs})
    return out


def _summary(m: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("total_return_pct", "cagr_pct", "max_drawdown_pct", "sharpe", "win_rate_pct",
            "trades", "exposure_pct", "session_closes")
    return {k: m[k] for k in keys if k in m}


def run_batch(
    bars_by_symbol: dict[str, list[Bar]], variants: list[dict], *, metric: str,
    initial_cash: Decimal, fee_rule: FeeRuleData | Mapping[str, FeeRuleData],
    slippage_bps: int, lot_by_symbol: dict[str, Decimal],
    session_close: SessionClose | None = None,
) -> dict:
    research.check_metric(metric)
    variants = validate_variants(variants)
    cfg = {"initial_cash": initial_cash, "fee_rule": fee_rule,
           "slippage_bps": slippage_bps, "lot_by_symbol": lot_by_symbol,
           "session_close": session_close}
    warnings: set[str] = set()
    baselines: dict[tuple[str, ...], dict] = {}

    def subset(syms: list[str]) -> dict[str, list[Bar]]:
        return {s: bars_by_symbol.get(s, []) for s in syms}

    def baseline(syms: list[str]) -> dict:
        key = tuple(syms)
        if key not in baselines:
            out = run_backtest(subset(syms), BENCHMARK, {}, **cfg)
            baselines[key] = _summary(out["metrics"])
        return baselines[key]

    rows: list[dict] = []
    outs: dict[int, dict] = {}
    for n, v in enumerate(variants, start=1):
        out = run_backtest(subset(v["symbols"]), v["strategy"], v["params"], **cfg)
        warnings.update(out["warnings"])
        m = _summary(out["metrics"])
        bh = baseline(v["symbols"])
        vs = _q(Decimal(str(m["total_return_pct"])) - Decimal(str(bh["total_return_pct"])))
        rows.append({"variant": n, "strategy": v["strategy"], "params": v["params"],
                     "symbols": v["symbols"], "metrics": m,
                     "buy_and_hold_return_pct": bh["total_return_pct"],
                     "vs_buy_and_hold_pct": vs, "beats_buy_and_hold": vs > 0,
                     "_score": research.score(m, metric)})
        outs[n] = out
    rows.sort(key=lambda r: (-r["_score"], r["variant"]))
    details: dict[int, dict] = {}
    for rank, r in enumerate(rows, start=1):
        r["rank"] = rank
        del r["_score"]
        if rank <= MAX_DETAILED:
            out = outs[r["variant"]]
            if len(out["trades"]) > MAX_TRADES_STORED:
                out["trades"] = out["trades"][:MAX_TRADES_STORED]
                out["warnings"] = [*out["warnings"], f"trades_truncated:{MAX_TRADES_STORED}"]
            details[r["variant"]] = out
    result = {
        "metric": metric,
        "variants": len(rows),
        "beat_buy_and_hold": sum(1 for r in rows if r["beats_buy_and_hold"]),
        "rows": [{k: r[k] for k in ("rank", "variant", "strategy", "params", "symbols",
                                    "metrics", "buy_and_hold_return_pct",
                                    "vs_buy_and_hold_pct", "beats_buy_and_hold")}
                 for r in rows],
        "baselines": [{"symbols": list(k), "metrics": m} for k, m in baselines.items()],
        "details": details,
        "warnings": sorted(warnings),
    }
    if session_close is not None:
        result["session_close_minutes"] = session_close.minutes
    return result


__all__ = [
    "MAX_DETAILED",
    "MAX_SYMBOLS",
    "MAX_SYMBOL_RUNS",
    "MAX_VARIANTS",
    "expand",
    "run_batch",
    "validate_variants",
]
