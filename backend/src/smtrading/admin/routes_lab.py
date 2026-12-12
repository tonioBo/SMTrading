"""Admin API of the «Sperimentatore» area: read only, for every portal user (admin and
viewer), never MCP. The decisions stay with the CEO and the Sperimentatore.

    GET /api/lab   {strategies, slots_free, recent_runs, nights, laboratorio, consumption, cage}
        strategies: get_lab_status's items (`mcp.tools_lab.lab_views`, the same builder) plus
            promoted_at (last entered «new»), retired_at (last entered «ritirata» /
            «respinta»), reason (the CEO's last decision on the ref: its reason, else its
            summary; null without a decision), signals_day and signals ([{symbol, signal}] of
            the newest night); the code is read apart;
        recent_runs: the newest RECENT_RUNS lab runs [{backtest_id, lab_ref, kind, status,
            from_date, to_date, created_at, finished_at, metrics, error (without the error
            code), lookahead (sbirciata | non_deterministico | errore | null)}];
        nights: the newest NIGHTS nightly runs [{ref, day, status (ok | errore |
            gabbia_ferma), message}];
        laboratorio: {portfolio_id, name, code, equity_eur, cash_eur, positions} | null: the old
            shared Laboratorio, read only for its history (owner 12/12: no new entries);
        prove: the trials, one hidden portfolio per strategy in trial (`lab.prove`, owner 12/12)
            {aperte, capitale_eur (4.000 per open trial valued now), totale_eur (their equity), items: [{ref,
            portfolio_id, name, iniziata_at, finita_at, motivo, archiviata, equity_eur, cash_eur,
            positions (count), linea: [{day, equity_eur}] (its day opens, then its latest value)}]}:
            the open trials first, then the newest ended ones (at most PROVE_MAX in all);
        consumption: {attempts_this_month (codes written this month, every agent),
            runs_today (lab runs queued today)};
        cage: {up, queued_jobs, last_night, last_error} (the «Laboratorio» health section);
        guard: the usage guard (`lab.guard.guard_dto`): the threshold over which the nightly
            research stops and the host guard's last report.
    GET /api/lab/guard   the same `guard`.
    PUT /api/lab/guard   {threshold?, five_hour_threshold?} (at least one) -> as GET: admin
        only, audited (`admin:lab_guard`, with the previous values); integers
        THRESHOLD_MIN–THRESHOLD_MAX and FIVE_HOUR_MIN–FIVE_HOUR_MAX (400 otherwise). The host guard reads it (and writes
        its report) through the CLI in the api container: `lab-guard threshold|report`.
    GET /api/lab/{ref}/code   {ref, sha256, code}: the frozen code (404 when unknown).
"""

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select, text

from smtrading.activity.models import Decision, DecisionKind
from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_access, require_admin
from smtrading.admin.common import DisplayQuotes, _transaction
from smtrading.admin.schemas import LabGuardIn
from smtrading.admin.system_health import lab_health
from smtrading.agents.service import write_audit
from smtrading.backtest.models import Backtest
from smtrading.lab import guard
from smtrading.lab.lifecycle import NEW, REJECTED, RETIRED, LabState
from smtrading.lab.models import LabNight, LabSignal, LabStrategy
from smtrading.lab.runner import ROME, get_lab_strategy, lab_portfolio
from smtrading.mcp.dto import position_valuation_dto, to_jsonable
from smtrading.mcp.tools_lab import lab_views, slots_free
from smtrading.valuation.service import value_portfolio

router = APIRouter(prefix="/api", tags=["lab"], dependencies=[Depends(require_access)])

RECENT_RUNS = 30
NIGHTS = 40
_CODE_PREFIX = re.compile(r"^[A-Z_]+: ")
# the cage's verdicts (lab.checks.verdict) by the words of their message
_LOOKAHEAD = (("informazioni future", "sbirciata"), ("non è deterministica", "non_deterministico"),
              ("andato in errore", "errore"))


def rejection(error: str | None) -> tuple[str | None, str | None]:
    """(the error without its code, the look-ahead check's reason or None)."""
    if not error:
        return None, None
    msg = _CODE_PREFIX.sub("", error, count=1)
    return msg, next((r for words, r in _LOOKAHEAD if words in msg), None)


def _entered(state: LabState | None, *statuses: str) -> datetime | None:
    if state is None:
        return None
    return max((at for at in (state.entered(s) for s in statuses) if at), default=None)


async def _reasons(session) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for d in await session.scalars(
            select(Decision).where(Decision.kind == DecisionKind.strategy,
                                   Decision.details["ref"].astext.like("LAB-%"))
            .order_by(Decision.id)):
        out[str((d.details or {}).get("ref")).strip().upper()] = d.reason or d.summary
    return out


async def _signals(session, refs: list[str]) -> dict[str, tuple[Any, list[dict]]]:
    if not refs:
        return {}
    newest = (select(LabSignal.ref, func.max(LabSignal.day).label("day"))
              .where(LabSignal.ref.in_(refs)).group_by(LabSignal.ref).subquery())
    out: dict[str, tuple[Any, list[dict]]] = {}
    for r in (await session.execute(
            select(LabSignal).join(newest, (LabSignal.ref == newest.c.ref)
                                   & (LabSignal.day == newest.c.day))
            .order_by(LabSignal.ref, LabSignal.symbol))).scalars():
        out.setdefault(r.ref, (r.day, []))[1].append({"symbol": r.symbol, "signal": r.signal})
    return out


async def _recent_runs(session) -> list[dict[str, Any]]:
    out = []
    for bt in await session.scalars(
            select(Backtest).where(Backtest.strategy == "lab")
            .order_by(Backtest.created_at.desc()).limit(RECENT_RUNS)):
        params = bt.params or {}
        result = bt.result if isinstance(bt.result, dict) else {}
        metrics = result.get("metrics")
        error, lookahead = rejection(bt.error)
        out.append({"backtest_id": bt.id, "lab_ref": params.get("lab_ref"),
                    "kind": params.get("kind"), "status": getattr(bt.status, "value", bt.status),
                    "from_date": bt.start.date(), "to_date": bt.end.date(),
                    "created_at": bt.created_at, "finished_at": bt.finished_at,
                    "metrics": metrics if isinstance(metrics, dict) else None,
                    "error": error, "lookahead": lookahead})
    return out


async def _laboratorio(session, qs, redis) -> dict[str, Any] | None:
    pf = await lab_portfolio(session)
    if pf is None:
        return None
    v = await value_portfolio(session, qs, pf.id, redis=redis)
    return {"portfolio_id": pf.id, "name": pf.name, "code": pf.code,
            "equity_eur": v.equity_eur, "cash_eur": v.cash_eur,
            "positions": [position_valuation_dto(p) for p in v.positions]}


PROVE_MAX = 20


async def _linea(session, pid) -> list[dict[str, Any]]:
    """One point per day: its `day_open` snapshot, the last day closed by the latest snapshot."""
    from smtrading.risk.models import EquitySnapshot, SnapshotKind
    points = {d: e for d, e in (await session.execute(
        select(EquitySnapshot.local_date, EquitySnapshot.equity_eur).where(
            EquitySnapshot.portfolio_id == pid, EquitySnapshot.kind == SnapshotKind.day_open)
        .order_by(EquitySnapshot.local_date))).all() if d is not None}
    last = (await session.execute(
        select(EquitySnapshot.ts, EquitySnapshot.equity_eur).where(EquitySnapshot.portfolio_id == pid)
        .order_by(EquitySnapshot.ts.desc(), EquitySnapshot.id.desc()).limit(1))).first()
    if last is not None:
        points[last[0].astimezone(ROME).date()] = last[1]
    return [{"day": d, "equity_eur": v} for d, v in sorted(points.items())]


async def _prove(session, qs, redis) -> dict[str, Any]:
    from smtrading.common.errors import SMTError
    from smtrading.lab.models import LabProva
    from smtrading.lab.prove import CAPITALE
    from smtrading.portfolios.models import Portfolio, PortfolioStatus
    rows = list(await session.scalars(select(LabProva).order_by(
        LabProva.finita_at.is_(None).desc(), LabProva.finita_at.desc(), LabProva.id.desc()).limit(PROVE_MAX)))
    items = []
    total = 0
    valued = 0
    for t in rows:
        p = await session.get(Portfolio, t.portfolio_id)
        equity = cash = None
        positions = 0
        try:
            v = await value_portfolio(session, qs, t.portfolio_id, redis=redis)
            equity, cash, positions = v.equity_eur, v.cash_eur, len(v.positions)
        except SMTError:
            pass
        if t.finita_at is None and equity is not None:
            total += equity
            valued += 1
        items.append({"ref": t.ref, "portfolio_id": t.portfolio_id, "name": p.name if p else None,
                      "iniziata_at": t.iniziata_at, "finita_at": t.finita_at, "motivo": t.motivo,
                      "archiviata": bool(p is not None and p.status == PortfolioStatus.archived),
                      "equity_eur": equity, "cash_eur": cash, "positions": positions,
                      "linea": await _linea(session, t.portfolio_id)})
    aperte = sum(1 for t in rows if t.finita_at is None)
    return {"aperte": aperte, "capitale_eur": CAPITALE * valued, "totale_eur": total, "items": items}


async def _consumption(session) -> dict[str, int]:
    now = datetime.now(UTC).astimezone(ROME)
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    attempts = await session.scalar(
        select(func.count()).select_from(LabStrategy).where(LabStrategy.created_at >= first))
    runs = await session.scalar(text(
        "SELECT count(*) FROM backtests WHERE strategy = 'lab' AND created_at >= :s"),
        {"s": today})
    return {"attempts_this_month": int(attempts or 0), "runs_today": int(runs or 0)}


@router.get("/lab")
async def lab_overview(session: DbSession, redis: RedisClient, qs: DisplayQuotes
                       ) -> dict[str, Any]:
    views, states = await lab_views(session, qs, redis)
    reasons = await _reasons(session)
    signals = await _signals(session, [v["ref"] for v in views])
    strategies = []
    for v in views:
        st = states.get(v["ref"])
        day, sigs = signals.get(v["ref"], (None, []))
        strategies.append({**v, "promoted_at": _entered(st, NEW),
                           "retired_at": _entered(st, RETIRED, REJECTED),
                           "reason": reasons.get(v["ref"]), "signals_day": day,
                           "signals": sigs})
    nights = [{"ref": n.ref, "day": n.day, "status": n.status, "message": n.message}
              for n in await session.scalars(
                  select(LabNight).order_by(LabNight.day.desc(), LabNight.ref).limit(NIGHTS))]
    health = await lab_health(session, redis)
    return to_jsonable({
        "strategies": strategies,
        "slots_free": slots_free(states),
        "recent_runs": await _recent_runs(session),
        "nights": nights,
        "laboratorio": await _laboratorio(session, qs, redis),
        "prove": await _prove(session, qs, redis),
        "consumption": await _consumption(session),
        "cage": {"up": health.get("cage_up"), "queued_jobs": health.get("queued_jobs"),
                 "last_night": health.get("last_night"), "last_error": health.get("last_error")},
        "guard": await guard.load_guard(session, datetime.now(UTC)),
    })


@router.get("/lab/guard")
async def get_lab_guard(session: DbSession) -> dict[str, Any]:
    return await guard.load_guard(session, datetime.now(UTC))


@router.put("/lab/guard", dependencies=[Depends(require_admin)])
async def put_lab_guard(body: LabGuardIn, user: CurrentUser, session: DbSession,
                        redis: RedisClient) -> dict[str, Any]:
    previous = await guard.load_settings(session)
    async with _transaction(session, redis):
        new = await guard.store_settings(session, body.model_dump())
        await write_audit(session, agent_id=None, method="admin:lab_guard",
                          params={"by": user.email, "threshold": new["threshold"],
                                  "previous": previous["threshold"],
                                  "five_hour_threshold": new[guard.FIVE_HOUR_KEY],
                                  "previous_five_hour": previous[guard.FIVE_HOUR_KEY]},
                          outcome="ok", latency_ms=0)
    return await guard.load_guard(session, datetime.now(UTC))


@router.get("/lab/{ref}/code")
async def lab_code(ref: str, session: DbSession) -> dict[str, Any]:
    ls = await get_lab_strategy(session, ref)
    return {"ref": ls.ref, "sha256": ls.sha256, "code": ls.code}
