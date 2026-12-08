"""Portfolio backtest: several strategies («sleeves», each a strategy, its params and its
symbols) sharing one capital. Pure (no I/O), long-only, Decimal money.

Signals are the backtest engine's (`strategies.signals`, computed at a bar's close from
the bars up to it) and execute at the next bar's open with slippage against the trader,
fees per symbol, whole lots. Each (sleeve, symbol) holds at most one position; two
sleeves may hold the same symbol.

Bar by bar on the common timeline (every symbol's timestamps), in this order:
1. exits on a sell signal, at the open;
2. entries on a buy signal (sleeve order, then symbol), refused (and counted) while
   the daily-loss breaker is tripped, while `max_positions` positions are open (optional:
   by default there is no fixed number, it emerges from the risk budget), when the total
   risk budget is used up, when the size falls under the minimum position, or when the
   cash buys no lot. Size by risk (owner decision of 02/12): each position risks
   `risk_pct` % of the equity (cash + positions at their last close), or `risk_eur` (the
   lower of the two when both are set), at a stop `stop_pct` % under the entry price, so
   a notional of risk / stop_pct, capped at `max_weight_pct` % of the equity and at the
   cash. Total risk at the stops (sum of qty x (entry - stop) over the open positions) is
   capped at `max_total_risk_pct` % of the equity when set (the research runner passes
   the portfolio's cap): an entry is reduced to the budget left, refused when nothing is
   left (`refused_risk_budget`). Minimum position (cost-aware): a notional under
   `min_position_eur`, or whose round-trip fees exceed `max_cost_pct` % of it (default
   1), is refused (`refused_min_size`);
3. stops: a position whose bar trades at or below its stop exits at the stop (at the
   open when the bar opens below it), the entry bar included;
4. the close marks the positions; the breaker compares the equity with the one at the
   start of the day: a loss of at least `max_daily_loss_pct` % of it (or
   `max_daily_loss_eur`, the lower of the two when both are set) trips it, and it keeps
   new entries off for the rest of that day and on the next bar (with daily bars, entries
   execute at the next open: the next session).

With `session_close` (intraday portfolios, as in the engine): no entries on the bars after
the session's cutoff (session close minus the safety minutes), on holidays or before the
open, and after the stops every position still open on the last bar ending at or before
the cutoff exits at its close (trade `exit`: "session_close", `metrics.session_closes`).

Result: metrics (the engine's, plus stops, breaker trips and refused entries), the equity
curve with its drawdown, per-sleeve contribution (net P/L over the initial cash, trades,
win rate, fees) and the correlation of the sleeves' daily returns (each sleeve's P/L
change over the previous day's equity; null with fewer than 3 days or a flat sleeve).
"""

import itertools
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any

from smtrading.backtest import precomputed, strategies
from smtrading.backtest.engine import (
    MAX_EQUITY_POINTS,
    _affordable_lots,
    _cagr_pct,
    _downsample,
    _fee,
    _max_drawdown_pct,
    _q,
    _sharpe,
)
from smtrading.backtest.session_close import EXIT_REASON, LAST, TRADABLE, SessionClose, plans
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.fees.calculator import FeeRuleData
from smtrading.marketdata.types import Bar

MAX_TRADES = 1000
DEFAULT_SIZING = {"risk_pct": Decimal(1), "risk_eur": None, "stop_pct": Decimal(5),
                  "max_positions": None, "max_weight_pct": Decimal(20),
                  "max_total_risk_pct": None, "min_position_eur": None,
                  "max_cost_pct": Decimal(1)}
_BOUNDS = {"risk_pct": (Decimal("0.01"), Decimal(5)),
           "risk_eur": (Decimal("0.01"), None),
           "stop_pct": (Decimal("0.5"), Decimal(50)),
           "max_weight_pct": (Decimal(1), Decimal(100)),
           "max_total_risk_pct": (Decimal("0.01"), Decimal(100)),
           "min_position_eur": (Decimal(0), None),
           "max_cost_pct": (Decimal(0), Decimal(100))}
_BPS = Decimal(10_000)


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def validate_sleeves(sleeves: Any) -> list[dict]:
    """[{strategy, params (normalised), symbols (as given, deduplicated)}]."""
    if not isinstance(sleeves, list) or not sleeves:
        raise _invalid("sleeves", "sleeves must be a non-empty list of "
                       "{strategy, params, symbols}")
    out = []
    for i, s in enumerate(sleeves):
        if not isinstance(s, dict) or not isinstance(s.get("strategy"), str):
            raise _invalid(f"sleeves[{i}]", "each sleeve needs a strategy")
        lab = s["strategy"] == precomputed.LAB
        allowed = {"strategy", "params", "symbols"} | (
            {"signals", "stop_pct"} if lab else set())
        unknown = set(s) - allowed
        if unknown:
            raise _invalid(f"sleeves[{i}]", f"unknown sleeve fields: {sorted(unknown)}")
        syms = s.get("symbols")
        if not isinstance(syms, list) or not syms or not all(
                isinstance(x, str) and x.strip() for x in syms):
            raise _invalid(f"sleeves[{i}].symbols", "symbols must be a non-empty list")
        if lab:  # signals from the cage; checked per symbol against the bars at run time
            if s.get("params"):
                raise _invalid(f"sleeves[{i}].params", "a lab sleeve takes no params")
            if not isinstance(s.get("signals"), dict):
                raise _invalid(f"sleeves[{i}].signals", "a lab sleeve needs its signals")
            out.append({"strategy": precomputed.LAB, "params": {},
                        "symbols": list(dict.fromkeys(syms)), "signals": s["signals"],
                        "stop_pct": precomputed.stop_pct(
                            {"stop_pct": s.get("stop_pct")}, f"sleeves[{i}]")})
            continue
        out.append({"strategy": s["strategy"],
                    "params": strategies.validate_params(s["strategy"], s.get("params")),
                    "symbols": list(dict.fromkeys(syms))})
    return out  # no cap on sleeves, symbols or pairs since 03/12/2026


def validate_sizing(sizing: Any) -> dict[str, Any]:
    if sizing is None:
        sizing = {}
    if not isinstance(sizing, dict):
        raise _invalid("sizing", "sizing must be an object")
    unknown = set(sizing) - set(DEFAULT_SIZING)
    if unknown:
        raise _invalid("sizing", f"unknown sizing fields: {sorted(unknown)}")
    out = dict(DEFAULT_SIZING)
    for k, v in sizing.items():
        if v is None and DEFAULT_SIZING[k] is None:  # optional, explicitly off
            continue
        if isinstance(v, bool) or not isinstance(v, int | float | str | Decimal):
            raise _invalid(f"sizing.{k}", f"{k} must be a number")
        try:
            d = Decimal(str(v))
        except ArithmeticError:
            raise _invalid(f"sizing.{k}", f"{k} must be a number") from None
        if k == "max_positions":
            if not d.is_finite() or d != d.to_integral_value() or d < 1:
                raise _invalid("sizing.max_positions",
                               "max_positions must be a positive integer")
            out[k] = int(d)
        else:
            lo, hi = _BOUNDS[k]
            if not d.is_finite() or d < lo or (hi is not None and d > hi):
                raise _invalid(f"sizing.{k}", f"{k} must be between {lo} and {hi}"
                               if hi is not None else f"{k} must be at least {lo}")
            out[k] = d
    return out


def _refused(counts: dict[str, int]) -> int:
    return sum(n for k, n in counts.items() if k.startswith("refused_"))


def _corr(a: list[Decimal], b: list[Decimal]) -> Decimal | None:
    n = len(a)
    if n < 3:
        return None
    with localcontext() as ctx:
        ctx.prec = 28
        ma, mb = sum(a, Decimal(0)) / n, sum(b, Decimal(0)) / n
        cov = sum(((x - ma) * (y - mb) for x, y in zip(a, b, strict=True)), Decimal(0))
        va = sum(((x - ma) ** 2 for x in a), Decimal(0))
        vb = sum(((y - mb) ** 2 for y in b), Decimal(0))
        if va == 0 or vb == 0:
            return None
        return _q(cov / (va * vb).sqrt())


def run_portfolio_backtest(
    bars_by_symbol: dict[str, list[Bar]], sleeves: list[dict], *, initial_cash: Decimal,
    fee_rule: FeeRuleData | Mapping[str, FeeRuleData], slippage_bps: int,
    lot_by_symbol: dict[str, Decimal], sizing: dict | None = None,
    max_daily_loss_pct: Decimal | None = None, max_daily_loss_eur: Decimal | None = None,
    session_close: SessionClose | None = None,
) -> dict:
    sleeves = validate_sleeves(sleeves)
    size = validate_sizing(sizing)
    slip = Decimal(slippage_bps) / _BPS
    risk, stop_pct = size["risk_pct"] / 100, size["stop_pct"] / 100
    weight = size["max_weight_pct"] / 100
    total_risk = (size["max_total_risk_pct"] / 100
                  if size["max_total_risk_pct"] is not None else None)
    cost_cap = size["max_cost_pct"] / 100
    bars = {s: sorted(b, key=lambda x: x.ts) for s, b in bars_by_symbol.items()}
    at: dict[str, dict[datetime, int]] = {
        s: {b.ts: i for i, b in enumerate(bs)} for s, bs in bars.items()}
    warnings: list[str] = []
    day_plans = plans(bars, session_close, warnings)
    pairs: list[tuple[int, str]] = []
    sigs: dict[tuple[int, str], list[str]] = {}
    for k, sl in enumerate(sleeves):
        lab = sl["strategy"] == precomputed.LAB
        need = 1 if lab else strategies.min_bars(sl["strategy"], sl["params"])
        for sym in sl["symbols"]:
            series = bars.get(sym, [])
            if len(series) < need:
                warnings.append(f"insufficient_data:{k + 1}:{sym}")
                continue
            pairs.append((k, sym))
            sigs[(k, sym)] = (
                precomputed.check(sl["signals"], {sym: len(series)},
                                  f"sleeves[{k}].signals")[sym] if lab
                else strategies.signals(series, sl["strategy"], sl["params"]))

    def rule(sym: str) -> FeeRuleData:
        return fee_rule[sym] if isinstance(fee_rule, Mapping) else fee_rule

    timeline = sorted({b.ts for bs in bars.values() for b in bs})
    cash = initial_cash
    pos: dict[tuple[int, str], dict[str, Any]] = {}
    last_close: dict[str, Decimal] = {}
    realized = [Decimal(0)] * len(sleeves)
    fees = [Decimal(0)] * len(sleeves)
    closed = [[0, 0] for _ in sleeves]  # trades, wins
    trades: list[dict] = []
    counts = {"stops": 0, "breaker_trips": 0, "refused_max_positions": 0,
              "refused_breaker": 0, "refused_cash": 0, "refused_risk_budget": 0,
              "refused_min_size": 0,
              **({} if session_close is None else {"session_closes": 0})}
    breaker_events: list[dict] = []
    curve: list[tuple[datetime, Decimal]] = []
    exposure: list[Decimal] = []
    sleeve_daily: dict[date, list[Decimal]] = {}
    equity_daily: dict[date, Decimal] = {}
    day: date | None = None
    day_start = initial_cash
    blocked_day: date | None = None
    blocked_index = -1
    last_entry: datetime | None = None
    refused_before_last_entry = 0

    def marked() -> Decimal:
        return cash + sum((p["qty"] * last_close.get(s, p["price"])
                           for (_, s), p in pos.items()), Decimal(0))

    def close(pair: tuple[int, str], price: Decimal, ts: datetime, reason: str) -> None:
        nonlocal cash
        p = pos.pop(pair)
        k, sym = pair
        fee = _fee(rule(sym), p["qty"] * price)
        proceeds = p["qty"] * price - fee
        pnl = proceeds - (p["qty"] * p["price"] + p["fee"])
        cash += proceeds
        realized[k] += pnl
        fees[k] += fee
        closed[k][0] += 1
        closed[k][1] += pnl > 0
        trades.append({"sleeve": k + 1, "symbol": sym, "entry_ts": p["ts"],
                       "entry_price": p["price"], "exit_ts": ts, "exit_price": price,
                       "qty": p["qty"], "pnl": pnl, "fees": p["fee"] + fee,
                       "exit": reason})

    def action(pair: tuple[int, str], i: int) -> str:
        if sleeves[pair[0]]["strategy"] in strategies.IMMEDIATE:
            return "buy" if i == 0 or day_plans[pair[1]] is not None else "hold"
        return sigs[pair][i - 1] if i > 0 else "hold"

    for t, ts in enumerate(timeline):
        if ts.date() != day:
            day, day_start = ts.date(), marked()
        live = [(pair, at[pair[1]][ts]) for pair in pairs if ts in at[pair[1]]]
        for pair, i in live:  # 1. exits on signal
            if pair in pos and action(pair, i) == "sell":
                close(pair, bars[pair[1]][i].open * (1 - slip), ts, "signal")
        for pair, i in live:  # 2. entries
            if pair in pos or action(pair, i) != "buy":
                continue
            plan = day_plans[pair[1]]
            if plan is not None and plan[i] not in TRADABLE:
                continue
            if blocked_day == day or blocked_index == t:
                counts["refused_breaker"] += 1
                continue
            if size["max_positions"] is not None and len(pos) >= size["max_positions"]:
                counts["refused_max_positions"] += 1
                continue
            sym = pair[1]
            bar = bars[sym][i]
            equity = marked()
            price = bar.open * (1 + slip)
            at_risk = equity * risk
            if size["risk_eur"] is not None:
                at_risk = min(at_risk, size["risk_eur"])
            if total_risk is not None:
                left = equity * total_risk - sum(
                    (p["qty"] * (p["price"] - p["risk_stop"]) for p in pos.values()),
                    Decimal(0))
                if left <= 0:
                    counts["refused_risk_budget"] += 1
                    continue
                at_risk = min(at_risk, left)
            budget = min(at_risk / stop_pct, equity * weight, cash)
            lot = lot_by_symbol.get(sym, Decimal(1))
            lots = _affordable_lots(budget, price, lot, rule(sym))
            if lots <= 0:
                counts["refused_cash" if budget >= cash else "refused_min_size"] += 1
                continue
            qty = lots * lot
            fee = _fee(rule(sym), qty * price)
            if ((size["min_position_eur"] is not None
                 and qty * price < size["min_position_eur"])
                    or 2 * fee > qty * price * cost_cap):
                counts["refused_min_size"] += 1
                continue
            cash -= qty * price + fee
            fees[pair[0]] += fee
            last_entry = ts
            refused_before_last_entry = _refused(counts)
            own = sleeves[pair[0]].get("stop_pct")  # a lab sleeve: its own stop or none
            lab = sleeves[pair[0]]["strategy"] == precomputed.LAB
            pos[pair] = {"qty": qty, "price": price, "fee": fee, "ts": ts,
                         "risk_stop": price * (1 - stop_pct),
                         "stop": (price * (1 - own / 100) if own is not None else None)
                         if lab else price * (1 - stop_pct)}
        for pair, i in live:  # 3. stops
            p = pos.get(pair)
            bar = bars[pair[1]][i]
            if p is not None and p["stop"] is not None and bar.low <= p["stop"]:
                counts["stops"] += 1
                close(pair, min(bar.open, p["stop"]) * (1 - slip), ts, "stop")
        for pair, i in live:  # 3b. the session-close exit
            plan = day_plans[pair[1]]
            if pair in pos and plan is not None and plan[i] == LAST:
                counts["session_closes"] += 1
                close(pair, bars[pair[1]][i].close * (1 - slip), ts, EXIT_REASON)
        for sym in bars:  # 4. close: marks and breaker
            if ts in at[sym]:
                last_close[sym] = bars[sym][at[sym][ts]].close
        equity = marked()
        curve.append((ts, equity))
        invested = equity - cash
        exposure.append(invested / equity * 100 if equity > 0 else Decimal(0))
        limits = [x for x in (
            day_start * max_daily_loss_pct / 100 if max_daily_loss_pct else None,
            max_daily_loss_eur or None) if x is not None]
        if limits and blocked_day != day and day_start - equity >= min(limits):
            counts["breaker_trips"] += 1
            blocked_day, blocked_index = day, t + 1
            breaker_events.append({"ts": ts, "loss": _q(day_start - equity),
                                   "day_start_equity": _q(day_start)})
        sleeve_daily[day] = [
            realized[k] + sum((p["qty"] * last_close[s] - p["qty"] * p["price"] - p["fee"]
                               for (kk, s), p in pos.items() if kk == k), Decimal(0))
            for k in range(len(sleeves))]
        equity_daily[day] = equity

    final = curve[-1][1] if curve else initial_cash
    days = sorted(sleeve_daily)
    rets: list[list[Decimal]] = [[] for _ in sleeves]
    for a, b in itertools.pairwise(days):
        base = equity_daily[a]
        for k in range(len(sleeves)):
            rets[k].append((sleeve_daily[b][k] - sleeve_daily[a][k]) / base
                           if base > 0 else Decimal(0))
    labels = [f"{k + 1}:{s['strategy']}" for k, s in enumerate(sleeves)]
    matrix = [[Decimal(1) if i == j else _corr(rets[i], rets[j])
               for j in range(len(sleeves))] for i in range(len(sleeves))]
    end_pnl = sleeve_daily[days[-1]] if days else [Decimal(0)] * len(sleeves)
    contribution = [{
        "sleeve": k + 1, "strategy": s["strategy"], "params": s["params"],
        "symbols": s["symbols"], "pnl": _q(end_pnl[k]), "realized_pnl": _q(realized[k]),
        "contribution_pct": _q(end_pnl[k] / initial_cash * 100),
        "trades": closed[k][0],
        "win_rate_pct": _q(Decimal(closed[k][1]) / closed[k][0] * 100) if closed[k][0]
        else Decimal(0),
        "fees": _q(fees[k]),
    } for k, s in enumerate(sleeves)]
    wins = sum(1 for t in trades if t["pnl"] > 0)
    if len(curve) > 1 and curve[-1][0] - curve[0][0] < timedelta(days=365):
        warnings.append("cagr_annualised_from_short_span")
    metrics = {
        "total_return_pct": _q((final / initial_cash - 1) * 100),
        "cagr_pct": _cagr_pct(initial_cash, final, curve[0][0], curve[-1][0])
        if len(curve) > 1 else Decimal(0),
        "max_drawdown_pct": _max_drawdown_pct([e for _, e in curve]),
        "sharpe": _sharpe(curve),
        "win_rate_pct": _q(Decimal(wins) / len(trades) * 100) if trades else Decimal(0),
        "trades": len(trades),
        "exposure_pct": _q(sum(exposure, Decimal(0)) / len(exposure)) if exposure
        else Decimal(0),
        **counts,
    }
    peak = Decimal(0)
    points = []
    for ts, e in curve:
        peak = max(peak, e)
        points.append({"ts": ts, "equity": _q(e),
                       "drawdown_pct": _q((peak - e) / peak * 100) if peak > 0
                       else Decimal(0)})
    trades.sort(key=lambda x: (x["entry_ts"], x["sleeve"], x["symbol"]))
    if len(trades) > MAX_TRADES:
        warnings.append(f"trades_truncated:{MAX_TRADES}")
    warnings += [f"refused_entries:{k.removeprefix('refused_')}:{n}"
                 for k, n in counts.items() if k.startswith("refused_") and n]
    after = _refused(counts) - refused_before_last_entry
    if after:  # entries kept being refused after the last one that went through
        since = last_entry.date().isoformat() if last_entry is not None else "start"
        warnings.append(f"no_entries_after:{since}:refused:{after}")
    return {
        "metrics": metrics,
        "equity": _downsample(points, MAX_EQUITY_POINTS),
        "contribution": contribution,
        "correlation": {"labels": labels, "matrix": matrix},
        "breaker_events": breaker_events[:100],
        "trades": trades[:MAX_TRADES],
        "sizing": size,
        "max_daily_loss_pct": max_daily_loss_pct,
        "max_daily_loss_eur": max_daily_loss_eur,
        **({} if session_close is None else {"session_close_minutes": session_close.minutes}),
        "warnings": warnings,
    }


__all__ = ["run_portfolio_backtest", "validate_sizing",
           "validate_sleeves"]
