"""Lab backtests: a development run on data that never reaches the last 12 months, and one
final run («prova finale», hold-out) on exactly those months, once per frozen code. Each run
goes through the cage (look-ahead and determinism checks for development runs) and then the
usual simulator with the signals the code returned."""

import asyncio
import hashlib
import logging
import math
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.backtest.engine import run_backtest
from smtrading.backtest.models import Backtest, BacktestStatus
from smtrading.backtest.portfolio import run_portfolio_backtest
from smtrading.backtest.runner import LAB_TIMEOUT_S, zero_fee_rule
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.fees.resolver import load_rules
from smtrading.instruments.models import Instrument
from smtrading.lab import checks, jobs
from smtrading.lab.data import build_job_data
from smtrading.lab.declaration import Declaration, parse_declaration, parse_signals
from smtrading.lab.models import LAB_REF_SEQ, LabStrategy
from smtrading.marketdata.types import Bar
from smtrading.mcp.dto import to_jsonable
from smtrading.portfolios.models import Portfolio, PortfolioStatus

if TYPE_CHECKING:
    from smtrading.backtest.runner import BacktestRunner

Kind = Literal["sviluppo", "holdout"]
LAB_CASH = Decimal(4000)
# The portfolio simulator's sizing for lab runs (several symbols): the defaults, but without
# the round-trip cost check. Fees are still charged on every trade; on a 4000 sleeve with
# entries at ~20% of the equity the default check (round trip <= 1% of the notional) refuses
# every entry once the equity falls ~9%, so a run froze out of the market for good
# (LAB-7, LAB-9; Matteo 08/12).
LAB_SIZING = {"max_cost_pct": 100}
HOLDOUT_DAYS = 365
CAGE_WAIT_S = 7000.0
log = logging.getLogger(__name__)
ROME = ZoneInfo("Europe/Rome")


def _invalid(f: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": f})


def _it(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def lab_period(kind: Kind, start: date | None, end: date | None, today: date
               ) -> tuple[date, date, list[str]]:
    """(start, end, warnings). Development runs stop before the last 12 months."""
    hidden = today - timedelta(days=HOLDOUT_DAYS)
    if kind == "holdout":
        return hidden + timedelta(days=1), today, []
    if start is None or end is None or start >= end:
        raise _invalid("from_date", "indica from_date e to_date, con from_date prima di to_date")
    if start >= hidden:
        raise _invalid("from_date", f"gli ultimi 12 mesi (dal {_it(hidden + timedelta(days=1))}) "
                                    "sono riservati alla prova finale: scegli un periodo prima")
    if end > hidden:
        note = (f"periodo accorciato al {_it(hidden)}: gli ultimi 12 mesi sono riservati alla "
                "prova finale")
        return start, hidden, [note]
    return start, end, []


def data_start(start: date, warmup_days: int) -> date:
    """First day of data for ``warmup_days`` trading days before ``start`` (with margin)."""
    if warmup_days <= 0:
        return start
    return start - timedelta(days=math.ceil(warmup_days * 1.5) + 10)


def code_sha(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


async def create_lab_strategy(session: AsyncSession, agent_id: UUID | None, code: str,
                              decl: Declaration) -> LabStrategy:
    sha = code_sha(code)
    found = (await session.execute(select(LabStrategy).where(LabStrategy.sha256 == sha))
             ).scalar_one_or_none()
    if found is not None:
        return found
    n = await session.scalar(LAB_REF_SEQ.next_value())
    ls = LabStrategy(ref=f"LAB-{n}", agent_id=agent_id, code=code, sha256=sha,
                     declaration=decl.as_json())
    session.add(ls)
    await session.flush()
    return ls


async def attempts_this_month(session: AsyncSession, agent_id: UUID | None,
                              now: datetime | None = None) -> int:
    """Distinct codes the agent wrote this calendar month (Rome)."""
    local = (now or datetime.now(UTC)).astimezone(ROME)
    first = datetime(local.year, local.month, 1, tzinfo=ROME)
    return int(await session.scalar(
        select(func.count()).select_from(LabStrategy)
        .where(LabStrategy.agent_id == agent_id, LabStrategy.created_at >= first)) or 0)


async def get_lab_strategy(session: AsyncSession, ref: str) -> LabStrategy:
    ls = (await session.execute(select(LabStrategy).where(LabStrategy.ref == ref.strip().upper()))
          ).scalar_one_or_none()
    if ls is None:
        raise SMTError(ErrorCode.NOT_FOUND, f"strategia {ref} non trovata", {"field": "lab_ref"})
    return ls


async def lab_portfolio(session: AsyncSession) -> Portfolio | None:
    return (await session.execute(
        select(Portfolio).where(Portfolio.lab.is_(True),
                                Portfolio.status != PortfolioStatus.archived)
        .order_by(Portfolio.created_at).limit(1))).scalar_one_or_none()


def _utc(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=UTC)


async def _development_passed(session: AsyncSession, ref: str) -> bool:
    """A development run of this code completed (completed = the look-ahead check passed)."""
    return int(await session.scalar(
        select(func.count()).select_from(Backtest)
        .where(Backtest.strategy == "lab", Backtest.params["lab_ref"].astext == ref,
               Backtest.params["kind"].astext == "sviluppo",
               Backtest.status == BacktestStatus.completed)) or 0) > 0


async def release_holdout(sm, backtest_id: UUID) -> None:
    """A hold-out run that failed for a reason not of the code (data not built, cage down or
    late, a stop): the code may run its final run again."""
    async with sm() as s:
        await s.execute(update(LabStrategy).where(LabStrategy.holdout_backtest_id == backtest_id)
                        .values(holdout_backtest_id=None))
        await s.commit()


async def enqueue_lab_backtest(
    session: AsyncSession, agent_id: UUID | None, ref: str, kind: Kind,
    start: date | None = None, end: date | None = None, *, today: date | None = None,
    initial_cash: Decimal = LAB_CASH,
) -> Backtest:
    ls = await get_lab_strategy(session, ref)
    today = today or datetime.now(ROME).date()
    if kind == "holdout" and ls.holdout_backtest_id is not None:
        raise _invalid("lab_ref", f"prova finale già fatta per questo codice ({ls.ref}): "
                                  "una sola volta per codice")
    if kind == "holdout" and not await _development_passed(session, ls.ref):
        raise _invalid("lab_ref", f"prima la prova di sviluppo: serve un backtest di sviluppo "
                                  f"di {ls.ref} finito senza informazioni future "
                                  "(run_lab_backtest), poi la prova finale")
    start, end, warn = lab_period(kind, start, end, today)
    decl = parse_declaration(ls.declaration)
    pf = await lab_portfolio(session)
    bt = Backtest(agent_id=agent_id, strategy="lab", symbols=decl.universe, timeframe="1d",
                  start=_utc(start), end=_utc(end), initial_cash=initial_cash,
                  params={"lab_ref": ls.ref, "kind": kind, "warnings": warn},
                  portfolio_id=pf.id if pf else None, status=BacktestStatus.queued, warnings=[])
    session.add(bt)
    await session.flush()
    ls.last_backtest_id = bt.id
    if kind == "holdout":
        ls.holdout_backtest_id = bt.id
    await session.flush()
    return bt


def read_job_bars(job: jobs.Path) -> dict[str, list[Bar]]:
    df = pd.read_parquet(job / "data" / "bars_1d.parquet")
    out: dict[str, list[Bar]] = {}
    if not len(df):
        return out
    df = df.sort_values(["symbol", "day"])
    for r in df.itertuples(index=False):
        d = pd.Timestamp(r.day).date()
        out.setdefault(str(r.symbol), []).append(Bar(
            ts=_utc(d), open=Decimal(str(r.open)), high=Decimal(str(r.high)),
            low=Decimal(str(r.low)), close=Decimal(str(r.close)),
            volume=Decimal(str(r.volume)) if r.volume == r.volume else Decimal(0)))
    return out


async def compute_lab(runner: "BacktestRunner", backtest_id: UUID) -> tuple[dict, list[str]]:
    """A lab backtest. A hold-out run that fails before the cage's results are in (data, cage,
    timeout, a stop) is not the code's fault: its hold-out is released (:func:`release_holdout`);
    a failure of the code (look-ahead, errors, bad signals) keeps it done."""
    state = {"results_in": False}
    try:
        return await _compute_lab(runner, backtest_id, state)
    except BaseException:
        if not state["results_in"]:
            await _release_if_holdout(runner, backtest_id)
        raise


async def _release_if_holdout(runner: "BacktestRunner", backtest_id: UUID) -> None:
    try:
        async with runner._sm() as s:
            kind = await s.scalar(select(Backtest.params["kind"].astext)
                                  .where(Backtest.id == backtest_id))
        if kind == "holdout":
            await release_holdout(runner._sm, backtest_id)
    except Exception:
        log.exception("lab: hold-out of %s not released", backtest_id)


async def _compute_lab(runner: "BacktestRunner", backtest_id: UUID, state: dict
                       ) -> tuple[dict, list[str]]:
    async with runner._sm() as s:
        bt = await s.get(Backtest, backtest_id)
        assert bt is not None
        ls = await get_lab_strategy(s, bt.params["lab_ref"])
        decl = parse_declaration(ls.declaration)
        kind: Kind = bt.params.get("kind", "sviluppo")
        warnings: list[str] = list(bt.params.get("warnings") or [])
        start, end = bt.start.date(), bt.end.date()
        portfolio = await s.get(Portfolio, bt.portfolio_id) if bt.portfolio_id else None
        instruments = {n: i for n in decl.universe
                       if (i := await s.get(Instrument, n)) is not None}
        rules = await load_rules(s)
        job = jobs.job_dir(bt.id.hex)
        dstart = data_start(start, decl.warmup_days)
        try:
            rows = await build_job_data(s, decl, dstart, end, job)
        except BaseException:  # also a cancellation: no half-written job left behind
            jobs.cleanup(job)
            raise
        code, sha, cash = ls.code, ls.sha256, bt.initial_cash
    try:
        bars = read_job_bars(job)
        for sym in decl.universe:
            if sym not in bars:
                warnings.append(f"insufficient_data:{sym}")
        if not bars:
            raise _invalid("universe", "nessuna barra giornaliera nel periodo per l'universo")
        period_days = sorted({b.ts.date() for bs in bars.values() for b in bs
                              if b.ts.date() >= start})
        cuts = checks.cutoffs(period_days, sha) if kind == "sviluppo" else []
        runs = [{"name": "full", "cutoff": None}, {"name": "again", "cutoff": None}] + [
            {"name": checks.run_name(c), "cutoff": c.isoformat()} for c in cuts]
        jobs.submit(job, code, {"runs": runs, "universe": decl.universe,
                                "start": dstart.isoformat(), "end": end.isoformat()})
    except BaseException:
        jobs.cleanup(job)
        raise
    results = await jobs.wait(job, CAGE_WAIT_S)  # removes the folder however it ends
    state["results_in"] = True  # from here on a failure is the code's
    v = checks.verdict(results)
    if not v.ok:
        raise SMTError(ErrorCode.INVALID_ORDER, v.message or "strategia respinta",
                       {"field": "code", "lookahead": v.as_json()})
    days = {sym: [b.ts.date() for b in bs] for sym, bs in bars.items()}
    # a universe symbol without bars has nothing to trade; any other unknown symbol is refused
    sigs = parse_signals({k: v_ for k, v_ in results["full"]["signals"].items()
                          if k in days or k not in decl.universe}, days)
    sliced_bars, sliced_sigs = {}, {}
    for sym, bs in bars.items():
        first = next((i for i, b in enumerate(bs) if b.ts.date() >= start), len(bs))
        if first < len(bs):
            sliced_bars[sym], sliced_sigs[sym] = bs[first:], sigs[sym][first:]
    if not sliced_bars:
        raise _invalid("from_date", "nessuna barra nel periodo dopo il riscaldamento")
    fee_rules = await runner._fee_rules(rules, instruments, bt.portfolio_id, warnings)
    for sym in sliced_bars:
        if sym not in fee_rules:  # not in the catalog: simulated without fees
            fee_rules[sym] = zero_fee_rule()
            warnings.append(f"no_fee_rule:{sym}")
    slippage = (portfolio.slippage_bps if portfolio and portfolio.slippage_bps is not None
                else runner._slippage_bps)
    lots = {n: i.lot_size for n, i in instruments.items()}
    stop = {} if decl.stop_pct is None else {"stop_pct": decl.stop_pct}
    if len(sliced_bars) == 1:
        result = await asyncio.to_thread(
            run_backtest, sliced_bars, "lab", stop, signals=sliced_sigs, initial_cash=cash,
            fee_rule=fee_rules, slippage_bps=slippage, lot_by_symbol=lots)
    else:
        result = await asyncio.to_thread(
            run_portfolio_backtest, sliced_bars,
            [{"strategy": "lab", "signals": sliced_sigs, "symbols": sorted(sliced_bars),
              **stop}],
            initial_cash=cash, fee_rule=fee_rules, slippage_bps=slippage, lot_by_symbol=lots,
            sizing=LAB_SIZING)
    warnings += result.get("warnings", [])
    result["slippage_bps"] = slippage
    result["lab"] = {"ref": bt.params["lab_ref"], "sha256": sha, "kind": kind,
                     "cutoffs": len(cuts), "rows": rows,
                     "runs_seconds": {k: r.get("seconds") for k, r in results.items()}}
    return to_jsonable(result), warnings


async def lab_backtest_count_today(session: AsyncSession, agent_id: UUID | None) -> int:
    start = datetime.now(ROME).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(await session.scalar(text(
        "SELECT count(*) FROM backtests WHERE strategy = 'lab' AND agent_id = :a "
        "AND created_at >= :s"), {"a": agent_id, "s": start}) or 0)


__all__ = ["CAGE_WAIT_S", "HOLDOUT_DAYS", "LAB_CASH", "LAB_SIZING", "LAB_TIMEOUT_S", "attempts_this_month",
           "code_sha", "compute_lab", "create_lab_strategy", "data_start", "enqueue_lab_backtest",
           "get_lab_strategy", "lab_backtest_count_today", "lab_period", "lab_portfolio"]
