"""How the cycle views see the controlled runs (E19).

- `effective`: the reader's copy of the routines (`paperclip.cycles`) as the views must judge it.
  With the switch on, a controlled routine is expected on SMTrading's schedule (its Paperclip
  trigger is off) and each skipped fire is an execution of its own (status SKIPPED), so «Salute
  del sistema» and the night page do not count it as missing; its triggers are marked `giri`, so
  the sentinel's missed-cycle check leaves them to `giri_findings`.
- `giri_findings`: the sentinel's check of the controlled fires, from SMTrading's register only (no
  Paperclip read needed): a fire GRACE old that was neither started nor skipped (no decision, too
  late, the request failed or never ended) is one Telegram event; so is, with a fresh copy of
  Paperclip's executions, a started fire GRACE old with no execution of its own (none created
  near the fire, none open at it) or whose execution was cancelled or blocked (`fallito`).
- `execution_of` / `execution_failed`: a started fire's real Paperclip execution (revisione 16/12).
- `nobody_starts`: switch off and a controlled routine without an enabled Paperclip schedule
  trigger: nobody starts it.
- `counts`: started / skipped per agent and day, for the nightly export to Sestante (`giri`)."""

import copy
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.giri.models import FALLITO, IN_CORSO, PAPERCLIP, PARTITO, SALTATO, STARTED, Giro
from smtrading.giri.routines import BY_ID, CONTROLLED, day_bounds, fires, local_day
from smtrading.giri.settings import giri_on
from smtrading.paperclip import cycles
from smtrading.sentinel.engine import Finding

SKIPPED = cycles.SKIPPED
GRACE = timedelta(minutes=20)
EXEC_BEFORE, EXEC_AFTER = timedelta(minutes=2), timedelta(minutes=30)  # an execution «of» a fire
FAILED_STATUSES = frozenset({"cancelled", "canceled", "blocked"})
LOOKBACK = timedelta(hours=3)
COUNT_SCHEMA = 1
_NOT_DECIDED = {
    None: "nessuna decisione registrata (il lavoro dei giri è fermo?)",
    "perso": "orario raggiunto troppo tardi: il lavoro dei giri era fermo",
    IN_CORSO: "richiesta a Paperclip rimasta in corso",
}


def _ts(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v))
    except (TypeError, ValueError):
        return None


def effective(state: dict[str, Any], on: bool, giri: list[dict[str, Any]]) -> dict[str, Any]:
    if not on:
        return state
    out = copy.deepcopy(state)
    for r in out.get("routines") or []:
        c = BY_ID.get(str(r.get("id")))
        if c is not None:
            r["triggers"] = [{"cron": c.cron, "tz": c.tz, "enabled": True, "giri": True}]
    for g in giri:
        if g.get("esito") == SALTATO and (fire := _ts(g.get("fire_at"))) is not None:
            out.setdefault("executions", []).append({
                "routine_id": g["routine_id"], "created_at": fire.isoformat(), "closed_at": fire.isoformat(),
                "status": SKIPPED, "identifier": None})
    return out


def nobody_starts(state: dict[str, Any], on: bool) -> list[str]:
    if on:
        return []
    out = []
    for r in state.get("routines") or []:
        if str(r.get("id")) in BY_ID and r.get("status") == "active" and not any(
                t.get("enabled") for t in r.get("triggers") or []):
            out.append(str(r.get("title") or r.get("id")))
    return out


def execution_of(routine_id: str, fire: datetime, executions: list[dict[str, Any]]) -> dict | None:
    """The Paperclip execution of a started fire: the first created from EXEC_BEFORE before to
    EXEC_AFTER after it; else one created earlier and still open at the fire (the run coalesced
    into it). None: none (yet)."""
    mine = [(e, _ts(e.get("created_at"))) for e in executions if str(e.get("routine_id")) == routine_id]
    near = sorted(((c, e) for e, c in mine if c is not None and fire - EXEC_BEFORE <= c < fire + EXEC_AFTER),
                  key=lambda x: x[0])
    if near:
        return near[0][1]
    for e, c in mine:
        closed = _ts(e.get("closed_at")) if e.get("closed_at") else None
        if c is not None and c < fire and (closed is None or closed >= fire):
            return e
    return None


def execution_failed(e: dict | None) -> bool:
    return e is not None and str(e.get("status") or "").lower() in FAILED_STATUSES


def giri_findings(rows: list[dict[str, Any]], now: datetime, on: bool, tz: str, *,
                  since: datetime | None = None,
                  executions: list[dict[str, Any]] | None = None) -> list[Finding]:
    """`since`: when the switch went on; earlier fires were Paperclip's, not judged.
    `executions`: the reader's copy when fresh (None: the started fires are not matched)."""
    if not on:
        return []
    by_fire = {(g["routine_id"], _ts(g["fire_at"])): g for g in rows}
    out = []
    zone = ZoneInfo(tz)
    for c in CONTROLLED:
        for fire in fires(c, max(now - LOOKBACK, since or now - LOOKBACK), now - GRACE + timedelta(seconds=1)):
            g = by_fire.get((c.routine_id, fire))
            esito = g.get("esito") if g else None
            if esito == SALTATO:
                continue
            if esito in (PARTITO, PAPERCLIP, FALLITO):
                if executions is None:
                    continue
                e = execution_of(c.routine_id, fire, executions)
                if e is not None and not execution_failed(e):
                    continue
                detail = ("partito, ma nessuna esecuzione in Paperclip" if e is None else
                          f"partito, ma l'esecuzione in Paperclip non è riuscita ({e.get('status')}"
                          f"{', ' + str(e.get('identifier')) if e.get('identifier') else ''})")
                out.append(Finding(
                    key=f"giro:esecuzione:{c.routine_id}:{fire.isoformat()}", kind="cycle", event=True,
                    title=f"Giro partito ma non fatto: «{c.title}» delle {fire.astimezone(zone):%H:%M}",
                    detail=detail))
                continue
            detail = _NOT_DECIDED.get(esito) or f"richiesta a Paperclip non riuscita: {g.get('errore') or '?'}"
            out.append(Finding(
                key=f"giro:{c.routine_id}:{fire.isoformat()}", kind="cycle", event=True,
                title=f"Giro né partito né saltato: «{c.title}» delle {fire.astimezone(zone):%H:%M}",
                detail=detail))
    return sorted(out, key=lambda f: f.key)


def counts(rows: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    """One row per agent with a controlled fire on the local `day`."""
    per: dict[str, Counter] = defaultdict(Counter)
    why: dict[str, Counter] = defaultdict(Counter)
    for g in rows:
        fire = _ts(g.get("fire_at"))
        if fire is None or local_day(fire) != day:
            continue
        agent = str(g.get("agente"))
        per[agent]["previsti"] += 1
        esito = g.get("esito")
        if esito in STARTED or esito == FALLITO:
            per[agent]["partiti"] += 1
            why[agent][str(g.get("perche") or "?")] += 1
        elif esito == SALTATO:
            per[agent]["saltati"] += 1
        else:
            per[agent]["non_decisi"] += 1
    return [{"schema": COUNT_SCHEMA, "giorno": day.isoformat(), "agente": a, "previsti": n["previsti"],
             "partiti": n["partiti"], "saltati": n["saltati"], "non_decisi": n["non_decisi"],
             "partiti_per_motivo": dict(sorted(why[a].items()))} for a, n in sorted(per.items())]


def _dto(g: Giro) -> dict[str, Any]:
    return {"routine_id": g.routine_id, "routine": g.routine, "agente": g.agente, "fire_at": g.fire_at,
            "esito": g.esito, "perche": g.perche, "motivi": g.motivi, "errore": g.errore}


async def load_rows(session: AsyncSession, start: datetime, end: datetime) -> list[dict[str, Any]]:
    return [_dto(g) for g in await session.scalars(
        select(Giro).where(Giro.fire_at >= start, Giro.fire_at < end).order_by(Giro.fire_at, Giro.routine_id))]


async def load_effective_cycles(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    """`paperclip.cycles.load_cycles` as the views must judge it (see `effective`)."""
    from datetime import UTC

    state = await cycles.load_cycles(session)
    on = await giri_on(session)
    if not on:
        return state
    now = now or datetime.now(UTC)
    return effective(state, on, await load_rows(session, now - timedelta(days=2), now + timedelta(days=1)))


async def day_counts(session: AsyncSession, day: date) -> list[dict[str, Any]]:
    start, end = day_bounds(day)
    return counts(await load_rows(session, start, end), day)
