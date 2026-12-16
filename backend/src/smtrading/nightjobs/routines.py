"""The agents' night cycles: the Paperclip routines whose schedule fires between 22:00 and 08:00.

Read from the Paperclip reader's copy (`app_settings["paperclip_cycles"]`: the routines with
their cron triggers, the routine executions of the last two days); never a call to Paperclip.
A fire of the night is matched with the execution created from 2 minutes before to MATCH
after it: done → ok, still open → in corso, cancelled → saltato; none once GRACE has passed →
saltato («nessuna esecuzione partita»: a fire coalesced into an execution still open creates
none). A trigger switched off (the Sperimentatore's usage guard switches off «Sera del
Laboratorio») → saltato «trigger spento»."""

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from smtrading.giri import vista as giri_vista
from smtrading.nightjobs.jobs import (
    AGENTE,
    IN_ATTESA,
    IN_CORSO,
    NON_PREVISTO,
    OK,
    SALTATO,
    Ctx,
    Outcome,
    _aware,
    hm,
    row,
)
from smtrading.nightjobs.plan import ROME, night_from
from smtrading.paperclip import cycles, model_costs
from smtrading.paperclip.issues import CLOSED_STATUSES

WEEK_NIGHTS = 8  # the current night and the next 7: the routines with a night fire
MATCH = timedelta(minutes=60)
BEFORE = timedelta(minutes=2)
GRACE = timedelta(minutes=20)
_DAYS = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]

# what the known night cycles do (docs/paperclip-agents); the others: «ciclo programmato»
WHAT = (
    ("Sera del Laboratorio", "Segnali notturni, ordini del Laboratorio e ricerca di nuove strategie"),
    ("Chiusura USA", "Ciclo serale del Portfolio Manager sull'ultima barra della giornata USA"),
    ("Sentinella rischio", "Controllo di limiti, perdita giornaliera e ordini aperti"),
    ("Sentinella portafogli", "Controllo di alert, posizioni e opportunità"),
    ("Scansione notizie", "Lettura delle notizie e segnalazioni al team"),
)


def _what(title: str) -> str:
    return next((w for k, w in WHAT if k in title), "Ciclo programmato dell'agente")


def _zone(tz: str | None) -> str:
    try:
        ZoneInfo(tz or "")
        return tz or "Europe/Rome"
    except (ZoneInfoNotFoundError, ValueError):
        return "Europe/Rome"


def _days(ds: set[int]) -> str:
    if len(ds) == 7:
        return "ogni giorno"
    if ds == set(range(5)):
        return "lun-ven"
    if ds == {5, 6}:
        return "sab-dom"
    return ",".join(_DAYS[d] for d in sorted(ds))


def schedule_text(fires: list[datetime]) -> str:
    """«lun-ven 22:00; sab-dom 22:00» from a week of fires (Rome time)."""
    by_time: dict[str, set[int]] = {}
    for f in fires:
        local = f.astimezone(ROME)
        by_time.setdefault(local.strftime("%H:%M"), set()).add(local.weekday())
    groups: dict[str, list[str]] = {}
    for t, ds in sorted(by_time.items(), key=lambda x: (x[0] < "12:00", x[0])):
        groups.setdefault(_days(ds), []).append(t)
    return "; ".join(f"{d} {', '.join(ts)}" for d, ts in groups.items())


def _fires(trigger: dict, start: datetime, end: datetime) -> list[datetime]:
    try:
        return cycles.fires(trigger["cron"], _zone(trigger.get("tz")), start, end)
    except (cycles.CronError, KeyError, TypeError):
        return []


def judge(fires: list[datetime], executions: list[dict], now: datetime) -> Outcome:
    """The night's fires of one routine against its executions."""
    states, starts, ends, done, skipped = [], [], [], 0, 0
    for f in fires:
        e = next((x for x in executions
                  if (c := _aware(x.get("created_at"))) is not None and f - BEFORE <= c < f + MATCH),
                 None)
        if e is None:
            states.append((IN_ATTESA if now < f else IN_CORSO if now < f + GRACE else SALTATO, f))
            continue
        status = str(e.get("status") or "").lower()
        if status == cycles.SKIPPED:  # the «giri semplici» control: nothing to decide, not run
            skipped += 1
            states.append((OK, f))
            continue
        starts.append(_aware(e["created_at"]))
        if status == "done":
            done += 1
            closed = _aware(e.get("closed_at"))
            if closed:
                ends.append(closed)
            states.append((OK, f))
        elif status in CLOSED_STATUSES:
            states.append((SALTATO, f))
        else:
            states.append((IN_CORSO, f))
    qty = f"{done}/{len(fires)} cicli completati" if len(fires) > 1 else None
    if skipped:
        qty = f"{done}/{len(fires) - skipped} cicli completati, {skipped} saltati dal controllo (niente da decidere)"
    inizio = min(starts) if starts else None
    fine = max(ends) if ends and len(ends) == len(starts) else None
    kinds = [s for s, _ in states]
    if SALTATO in kinds:
        when = ", ".join(hm(f) for s, f in states if s == SALTATO)
        return Outcome(SALTATO, f"nessuna esecuzione completata per il ciclo delle {when}",
                       inizio=inizio, fine=fine, quantita=qty)
    if IN_CORSO in kinds:
        return Outcome(IN_CORSO, inizio=inizio, quantita=qty)
    if IN_ATTESA in kinds and not done:
        return Outcome(IN_ATTESA, quantita=qty)
    return Outcome(OK if IN_ATTESA not in kinds else IN_CORSO, inizio=inizio, fine=fine, quantita=qty)


async def routine_rows(ctx: Ctx) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(the rows of the agents' night cycles, {read_at, error} of the reader's copy)."""
    state = await giri_vista.load_effective_cycles(ctx.session, ctx.now)
    names = {pid: (a or {}).get("name") or pid for pid, a in
             ((await model_costs.load_models(ctx.session)).get("agents") or {}).items()}
    guard = await ctx.app("lab_usage_guard_state")
    nights = [night_from(ctx.night.date + timedelta(days=i)) for i in range(WEEK_NIGHTS)]
    by_routine: dict[str | None, list[dict]] = {}
    for e in state.get("executions") or []:
        if isinstance(e, dict):
            by_routine.setdefault(e.get("routine_id"), []).append(e)
    out = []
    for r in state.get("routines") or []:
        if not isinstance(r, dict):
            continue
        triggers = [t for t in r.get("triggers") or [] if isinstance(t, dict)]
        on = [t for t in triggers if t.get("enabled")]
        off = [t for t in triggers if not t.get("enabled")]
        week = [f for n in nights[1:] for t in triggers for f in _fires(t, n.start, n.end)]
        tonight = [f for t in on for f in _fires(t, ctx.night.start, ctx.night.end)]
        tonight_off = [f for t in off for f in _fires(t, ctx.night.start, ctx.night.end)]
        if not week and not tonight and not tonight_off:
            continue
        upcoming = sorted(f for n in nights for t in on for f in _fires(t, n.start, n.end)
                          if f > ctx.now)
        title = str(r.get("title") or "")
        if r.get("status") != "active":
            result = Outcome(NON_PREVISTO, "routine in pausa su Paperclip")
            upcoming = []
        elif tonight:
            result = judge(sorted(tonight), by_routine.get(r.get("id"), []), ctx.now)
        elif tonight_off:
            why = "trigger spento"
            if "Laboratorio" in title and isinstance(guard, dict) and guard.get("state") == "pausa":
                why += f": la guardia del consumo ha messo in pausa la ricerca ({guard.get('reason') or 'sopra soglia'})"
            result = Outcome(SALTATO, why)
        else:
            result = Outcome(NON_PREVISTO, "non previsto stanotte")
        text = schedule_text(week) + (" (trigger spento)" if off and not on else "")
        occ = [(f, f + timedelta(minutes=10)) for f in sorted(tonight or tonight_off)]
        out.append(row(f"routine:{r.get('id')}", title, AGENTE, text, _what(title),
                       "copia di Paperclip (app_settings «paperclip_cycles»)", occ,
                       upcoming[0] if upcoming else None, result,
                       agente=names.get(r.get("agent_id") or "", None)))
    return out, {"letto_alle": state.get("read_at"), "errore": state.get("error")}
