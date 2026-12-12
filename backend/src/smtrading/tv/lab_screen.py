"""The TV screen «Sperimentatore»: the Laboratorio at a glance, read only, from the builders
of the portal page (`admin.routes_lab`, `mcp.tools_lab.lab_views`): no new numbers. The same
for every user (cached in-process for TTL_S: every TV polls it).

    lab_screen {screen, now, groups, runs, night, next_night, night_running, cage,
                slots_free, slots, laboratorio, guard, notes}

- groups: [{key: in_prova | attive | scartate, count, more, items}], the newest first, at most
  ITEMS_MAX items each: {ref, status, description (one line), over_cap, criteria (the
  promotion criteria's numbers), development / holdout ({status, metrics, reason} | null),
  nights_without_signals, reason (the CEO's last decision, one line)};
- runs: the newest RUNS_MAX trials {id, ref, kind, status, at, metrics, reason, lookahead};
- night: the newest night {day, counts {ok, errore, gabbia_ferma}, items [{ref, status,
  message}]} | null;
- next_night: the next nightly run (RUN_AT Europe/Rome, on a run day: Monday to Friday, every
  day with a crypto strategy active); night_running: tonight's run started and not written;
- cage: {status, summary, up, queued_jobs} (the «Laboratorio» section of the system health);
- laboratorio: {name, code, equity_eur, positions (count)} | null (the old shared one, history only);
- prove: the trials (`admin.routes_lab._prove`): {aperte, capitale_eur, totale_eur, items: [{ref,
  equity_eur, finita_at, motivo, linea}]} (at most ITEMS_MAX items, the open ones first);
- guard: the usage guard in one line {threshold, week_pct, state (attiva | pausa | spenta |
  null: never reported), since, stale (the guard silent for an hour), data_old (the usage
  older than 30 minutes), five_hour_threshold, five_hour_pct, five_hour_resets_at, paused_for
  (week | five_hour | null)} (`lab.guard`).

Metrics are the key ones only (return, max drawdown, trades). A failed trial's reason is one
line: a traceback's last line (the exception), else the first line, without the error code.
Never the code, its fingerprint or a whole error."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.admin.routes_lab import _laboratorio, _prove, _reasons, rejection
from smtrading.admin.system_health import lab_health
from smtrading.backtest.models import Backtest
from smtrading.flow.cache import TtlCache
from smtrading.lab import guard as lab_guard
from smtrading.lab import nightly as lab_nightly
from smtrading.lab.lifecycle import MAX_EXPERIMENTAL
from smtrading.lab.models import LabNight
from smtrading.lab.runner import ROME
from smtrading.mcp.tools_lab import lab_views, slots_free

TTL_S = 60
ITEMS_MAX = 6
RUNS_MAX = 8
REASON_MAX = 140
DESCRIPTION_MAX = 120
KEY_METRICS = ("total_return_pct", "max_drawdown_pct", "trades")
GROUPS = (("in_prova", ("in_prova",)), ("attive", ("sperimentale", "new", "new_reale")),
          ("scartate", ("respinta", "ritirata")))
GUARD_KEYS = ("threshold", "week_pct", "state", "since", "stale", "data_old",
              "five_hour_threshold", "five_hour_pct", "five_hour_resets_at", "paused_for")
NIGHT_STATUSES = (lab_nightly.NIGHT_OK, lab_nightly.ERROR, lab_nightly.GABBIA)

_cache = TtlCache(TTL_S)


def clear_cache() -> None:
    _cache.clear()


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def one_line(error: str | None) -> str | None:
    """A failed trial's reason in one line (web lib/lab.ts `shortReason`)."""
    lines = [x.strip() for x in (error or "").splitlines() if x.strip()]
    if not lines:
        return None
    tb = any("Traceback (most recent call last)" in x for x in lines)
    msg, _ = rejection(lines[-1] if tb else lines[0])
    return _cut(msg or "", REASON_MAX) or None


def _short(text: str | None, limit: int) -> str | None:
    text = " ".join((text or "").split())
    return _cut(text, limit) if text else None


def key_metrics(m: Any) -> dict[str, Any] | None:
    if not isinstance(m, dict):
        return None
    return {k: m[k] for k in KEY_METRICS if m.get(k) is not None}


def group_of(status: str) -> str | None:
    return next((k for k, statuses in GROUPS if status in statuses), None)


def next_night(now: datetime, *, has_crypto: bool) -> datetime:
    """The next nightly run: today at RUN_AT if not passed yet, else the next run day."""
    local = now.astimezone(ROME)
    d = local.date() if local.time() < lab_nightly.RUN_AT else local.date() + timedelta(days=1)
    while not lab_nightly.runs_on(d, has_crypto=has_crypto):
        d += timedelta(days=1)
    return datetime.combine(d, lab_nightly.RUN_AT, tzinfo=ROME)


def _run(r: dict | None) -> dict[str, Any] | None:
    if not r:
        return None
    return {"status": r.get("status"), "metrics": key_metrics(r.get("metrics")),
            "reason": one_line(r.get("error"))}


def _item(v: dict, reason: str | None) -> dict[str, Any]:
    return {"ref": v["ref"], "status": v["status"],
            "description": _short(v.get("description"), DESCRIPTION_MAX),
            "over_cap": v["over_cap"], "criteria": v.get("criteria"),
            "development": _run(v.get("development")), "holdout": _run(v.get("holdout")),
            "nights_without_signals": v.get("nights_without_signals", 0),
            "reason": _short(reason, REASON_MAX)}


async def _runs(session: AsyncSession) -> list[dict[str, Any]]:
    out = []
    for bt in await session.scalars(
            select(Backtest).where(Backtest.strategy == "lab")
            .order_by(Backtest.created_at.desc()).limit(RUNS_MAX)):
        params = bt.params or {}
        result = bt.result if isinstance(bt.result, dict) else {}
        _, lookahead = rejection(bt.error)
        out.append({"id": bt.id, "ref": params.get("lab_ref"), "kind": params.get("kind"),
                    "status": getattr(bt.status, "value", bt.status),
                    "at": bt.finished_at or bt.created_at,
                    "metrics": key_metrics(result.get("metrics")),
                    "reason": one_line(bt.error), "lookahead": lookahead})
    return out


async def _night(session: AsyncSession) -> dict[str, Any] | None:
    newest = await session.scalar(select(func.max(LabNight.day)))
    if newest is None:
        return None
    rows = list(await session.scalars(
        select(LabNight).where(LabNight.day == newest).order_by(LabNight.ref)))
    counts = {s: sum(1 for n in rows if n.status == s) for s in NIGHT_STATUSES}
    return {"day": newest, "counts": counts,
            "items": [{"ref": n.ref, "status": n.status,
                       "message": None if n.status == lab_nightly.NIGHT_OK
                       else one_line(n.message)} for n in rows]}


def _running(now: datetime, night: dict | None, active: bool, has_crypto: bool) -> bool:
    local = now.astimezone(ROME)
    today: date = local.date()
    return (active and local.time() >= lab_nightly.RUN_AT
            and lab_nightly.runs_on(today, has_crypto=has_crypto)
            and (night is None or night["day"] < today))


async def _body(session: AsyncSession, redis, qs, now: datetime) -> dict[str, Any]:
    views, states = await lab_views(session, qs, redis)
    reasons = await _reasons(session)
    groups = []
    for key, statuses in GROUPS:
        mine = [v for v in views if v["status"] in statuses]
        groups.append({"key": key, "count": len(mine), "more": max(0, len(mine) - ITEMS_MAX),
                       "items": [_item(v, reasons.get(v["ref"])) for v in mine[:ITEMS_MAX]]})
    active = [v for v in views if v["active"]]
    crypto = await lab_nightly.crypto_symbols(
        session, (str(x).upper() for v in active for x in v.get("universe") or []))
    night = await _night(session)
    health = await lab_health(session, redis)
    lab = await _laboratorio(session, qs, redis)
    trials = await _prove(session, qs, redis)
    g = await lab_guard.load_guard(session, now)
    return {
        "screen": "lab", "now": now, "groups": groups, "runs": await _runs(session),
        "night": night, "next_night": next_night(now, has_crypto=bool(crypto)),
        "night_running": _running(now, night, bool(active), bool(crypto)),
        "cage": {"status": health.get("status"), "summary": health.get("summary"),
                 "up": health.get("cage_up"), "queued_jobs": health.get("queued_jobs")},
        "slots_free": slots_free(states), "slots": MAX_EXPERIMENTAL,
        "laboratorio": None if lab is None else {
            "name": lab["name"], "code": lab["code"], "equity_eur": lab["equity_eur"],
            "positions": len(lab["positions"])},
        "prove": {"aperte": trials["aperte"], "capitale_eur": trials["capitale_eur"],
                  "totale_eur": trials["totale_eur"],
                  "items": [{k: i[k] for k in ("ref", "equity_eur", "finita_at", "motivo", "linea")}
                            for i in trials["items"][:ITEMS_MAX]]},
        "guard": {k: g[k] for k in GUARD_KEYS},
        "notes": [],
    }


async def lab_screen(session: AsyncSession, redis, qs, *, now: datetime | None = None
                     ) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    return await _cache.get("lab", lambda: _body(session, redis, qs, now))
