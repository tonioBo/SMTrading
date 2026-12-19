"""The night jobs of SMTrading and how the last night went, from the evidence they already leave.

Three owners («chi»): «programma» (the worker and the backup service), «agente» (the Paperclip
routines whose schedule fires between 22:00 and 08:00, read from the reader's copy
`app_settings["paperclip_cycles"]`), «PC» (what runs on the host, a static list: the usage
reader, the Sperimentatore's guard, Claude's 20-minute check).

Nothing new is tracked: each job is judged on what it already writes — `job_runs` (a daily job
claimed once done), its own tables (`neurograph_export_nights`, `neurograph_exports`,
`storico_sends`, `lab_nights`, `equity_snapshots`), `app_settings` (`backup.state`, the
guard's report) and Redis (`storico:lavoro`, `storico:dati:lavoro`, the raccolta's day totals,
`worker:jobs` for the always-on jobs). Where a job leaves only its completion time the bar
starts at the planned start. Outcomes (`esito`): ok, in_corso, in_attesa, saltato (with
`motivo`), errore (with `motivo`), non_previsto (not planned this night, or off),
nessuna_traccia (it leaves no evidence the portal can read). Read only: nothing here writes.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.instruments.market_hours import session_on
from smtrading.neurograph.models import NeurographExport, NeurographExportNight
from smtrading.nightjobs.plan import NEW_YORK, ROME, Night, Plan, next_start, occurrences
from smtrading.risk.models import AppSetting, EquitySnapshot, JobRun
from smtrading.storico.models import StoricoSend
from smtrading.worker.jobstate import read_jobs

log = logging.getLogger(__name__)

OK, IN_CORSO, IN_ATTESA = "ok", "in_corso", "in_attesa"
SALTATO, ERRORE, NON_PREVISTO, NESSUNA_TRACCIA = "saltato", "errore", "non_previsto", "nessuna_traccia"
PROGRAMMA, AGENTE, PC = "programma", "agente", "PC"

WEEKDAYS = frozenset(range(5))
EARLY = timedelta(minutes=5)  # evidence a little before the planned start still counts
LATE = timedelta(hours=2)  # ... and after the night's end (a daily job retried)
START_SLACK = timedelta(minutes=15)  # a first evidence this close to the planned start: it started then


@dataclass
class Outcome:
    esito: str
    motivo: str | None = None
    inizio: datetime | None = None
    fine: datetime | None = None
    quantita: str | None = None


def hm(ts: datetime | None) -> str:
    return ts.astimezone(ROME).strftime("%H:%M") if ts else "—"


def dmhm(ts: datetime) -> str:
    return ts.astimezone(ROME).strftime("%d/%m %H:%M")


def _aware(value: Any) -> datetime | None:
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value, UTC)
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo else None


def _num(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB".replace(".", ",")
    return f"{n / 1024 ** 2:.0f} MB"


class Ctx:
    """What the checks read, loaded once per request."""

    def __init__(self, session: AsyncSession, redis, now: datetime, night: Night,
                 settings=None) -> None:
        self.session, self.redis, self.now, self.night = session, redis, now, night
        self.settings = settings
        self._runs: list[JobRun] | None = None
        self._worker: dict[str, dict[str, Any]] | None = None
        self._app: dict[str, Any] = {}

    async def runs(self, *jobs: str) -> list[JobRun]:
        if self._runs is None:
            self._runs = list(await self.session.scalars(
                select(JobRun).where(JobRun.ran_at >= self.night.start - LATE,
                                     JobRun.ran_at < self.night.end + LATE)
                .order_by(JobRun.ran_at)))
        return [r for r in self._runs if r.job in jobs]

    async def app(self, key: str) -> Any:
        if key not in self._app:
            self._app[key] = await self.session.scalar(
                select(AppSetting.value).where(AppSetting.key == key))
        return self._app[key]

    async def redis_json(self, key: str) -> Any:
        try:
            raw = await self.redis.get(key)
            return json.loads(raw) if raw else None
        except Exception:
            log.debug("lavori notturni: %s not readable", key, exc_info=True)
            return None

    async def worker_jobs(self) -> dict[str, dict[str, Any]] | None:
        if self._worker is None:
            try:
                self._worker = (await read_jobs(self.redis))[1]
            except Exception:
                log.debug("lavori notturni: worker:jobs not readable", exc_info=True)
                return None
        return self._worker


Check = Callable[[Ctx, list[tuple[datetime, datetime]]], Awaitable[Outcome]]
PlanOf = Callable[[Ctx], Awaitable[Plan | None]]


@dataclass(frozen=True)
class Job:
    id: str
    nome: str
    chi: str
    orario: str
    cosa: str
    traccia: str
    plan: Plan | PlanOf
    check: Check
    off_reason: str = "spento"  # when `plan` gives None
    continuo: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def pending(ctx: Ctx, occ, grace: timedelta, missing: str) -> Outcome:
    """No evidence yet: waiting, running (inside the window and its grace) or skipped."""
    s, e = occ[0][0], occ[-1][1]
    if ctx.now < s:
        return Outcome(IN_ATTESA)
    if ctx.now < e + grace:
        return Outcome(IN_CORSO, inizio=s)
    return Outcome(SALTATO, missing)


def _span(occ, times: list[datetime]) -> tuple[datetime, datetime]:
    s, first, last = occ[0][0], min(times), max(times)
    return (s if s <= first <= s + START_SLACK else first), last


def runs_check(*jobs: str, key: Callable[[Ctx, Any, str], bool] | None = None,
               grace: timedelta = timedelta(hours=1), missing: str = "nessuna esecuzione registrata",
               quantity: Callable[[list[JobRun]], str | None] | None = None,
               done: Callable[[Ctx, Any, list[JobRun]], bool] | None = None) -> Check:
    """A job judged on its `job_runs` rows of the night (optionally of some keys)."""
    async def check(ctx: Ctx, occ) -> Outcome:
        rows = [r for r in await ctx.runs(*jobs)
                if r.ran_at >= occ[0][0] - EARLY and (key is None or key(ctx, occ, r.key))]
        if rows and (done is None or done(ctx, occ, rows)):
            inizio, fine = _span(occ, [r.ran_at for r in rows])
            return Outcome(OK, inizio=inizio, fine=fine,
                           quantita=quantity(rows) if quantity else None)
        out = pending(ctx, occ, grace, missing)
        if rows and out.esito == IN_CORSO:
            out.quantita = quantity(rows) if quantity else None
        return out
    return check


def _local_date(ts: datetime, tz) -> date:
    return ts.astimezone(tz).date()


# -- the checks with their own evidence -------------------------------------------------------

def _us_session(occ) -> bool:
    day = _local_date(occ[0][0], NEW_YORK)
    try:
        return session_on("NYSE", day) is not None
    except ValueError:
        return True


async def _trials_us(ctx: Ctx, occ) -> Outcome:
    """The «twins.evaluate» rows (`twins.core.JOB`): since the twins were retired (09/12) only the Ricerca's and the
    Laboratorio's test portfolios write them, through the shared rules engine."""
    if not _us_session(occ):
        return Outcome(NON_PREVISTO, "borsa USA chiusa")
    return await runs_check(
        "twins.evaluate", key=lambda c, o, k: ":NYSE:" in k or ":NASDAQ:" in k,
        grace=timedelta(hours=3),
        missing="nessuna valutazione registrata (nessuna prova in corso?)",
        quantity=lambda rows: f"{len(rows)} valutazioni (portafoglio di prova × borsa)")(ctx, occ)


async def _lab_nightly(ctx: Ctx, occ) -> Outcome:
    from smtrading.lab.models import LabNight
    day = ctx.night.date
    done = [r for r in await ctx.runs("lab.nightly") if r.key == day.isoformat()]
    nights = list(await ctx.session.scalars(select(LabNight).where(LabNight.day == day)))
    by: dict[str, int] = {}
    for n in nights:
        by[n.status] = by.get(n.status, 0) + 1
    words = {"ok": "ok", "errore": "codice in errore", "gabbia_ferma": "gabbia ferma"}
    qty = (f"{len(nights)} strategie: " + ", ".join(f"{v} {words.get(k, k)}" for k, v in sorted(by.items()))
           if nights else "nessuna strategia da calcolare stanotte")
    times = [n.created_at for n in nights]
    if done:
        inizio = min(times) if times else occ[0][0]
        bad = by.get("errore", 0) + by.get("gabbia_ferma", 0)
        return Outcome(ERRORE if bad else OK, motivo=qty if bad else None, inizio=inizio,
                       fine=done[0].ran_at, quantita=qty)
    out = pending(ctx, occ, timedelta(hours=2), "calcolo non completato")
    if nights:
        out.quantita = qty
    return out


async def _weekly_plan(ctx: Ctx) -> Plan | None:
    from smtrading.telegram.weekly_report_settings import load_weekly_report_settings
    s = await load_weekly_report_settings(ctx.session)
    return Plan(at=s.at, weekdays=frozenset({s.weekday})) if s.on else None


async def _monthly_report_plan(ctx: Ctx) -> Plan | None:
    from smtrading.newsllm.settings import load_switches
    from smtrading.resoconto.job import ALLE, SWITCH
    return Plan(at=ALLE, monthday=1) if (await load_switches(ctx.session))[SWITCH] else None


def _utc_day_key(suffix: str) -> Callable[[Ctx, Any, str], bool]:
    return lambda c, occ, k: k == f"{occ[0][0].astimezone(UTC).date().isoformat()}:{suffix}"


async def _storico_evening(ctx: Ctx, occ) -> Outcome:
    st = await ctx.redis_json("storico:lavoro") or {}
    if st.get("aggiornamento_serale") == ctx.night.date.isoformat():
        return Outcome(OK, inizio=occ[0][0], quantita="aggiornate le barre giornaliere del catalogo")
    return pending(ctx, occ, timedelta(hours=2), "aggiornamento serale non completato")


async def _storico_night(ctx: Ctx, occ) -> Outcome:
    st = await ctx.redis_json("storico:lavoro") or {}
    at = _aware(st.get("at"))
    p = st.get("passata") or {}
    qty = (f"ultima passata alle {hm(at)}: {_num(int(p.get('calls') or 0))} richieste, "
           f"{_num(int(p.get('bars') or 0))} barre") if at else None
    if at is not None and occ[0][0] <= at:
        errors = int(p.get("errors") or 0)
        esito = OK if ctx.now >= occ[0][1] else IN_CORSO
        return Outcome(esito, motivo=f"{errors} errori nell'ultima passata" if errors else None,
                       inizio=occ[0][0], fine=min(at, occ[0][1]), quantita=qty)
    return pending(ctx, occ, timedelta(minutes=30), "nessuna passata registrata stanotte")


async def _dati_snapshot(ctx: Ctx, occ) -> Outcome:
    st = (await ctx.redis_json("storico:dati:lavoro") or {}).get("istantanea") or {}
    at = _aware(st.get("at"))
    if at is None or at < occ[0][0] - EARLY:
        return pending(ctx, occ, timedelta(hours=1), "nessuna istantanea registrata stanotte")
    sources = {k: v for k, v in st.items() if k != "at"}
    bad = sorted(k for k, v in sources.items() if v != "ok")
    qty = f"{len(sources)} fonti lette, {len(sources) - len(bad)} ok"
    return Outcome(ERRORE if bad else OK, motivo=("non lette: " + ", ".join(bad)) if bad else None,
                   inizio=occ[0][0], fine=at, quantita=qty)


async def _dati_backfill(ctx: Ctx, occ) -> Outcome:
    st = (await ctx.redis_json("storico:dati:lavoro") or {}).get("recupero") or {}
    at = _aware(st.get("at"))
    if at is None or at < occ[0][0] - EARLY:
        return pending(ctx, occ, timedelta(minutes=30), "nessun recupero registrato stanotte")
    esito = st.get("esito")
    return Outcome(OK if ctx.now >= occ[0][1] else IN_CORSO,
                   motivo=str(esito)[:200] if esito else None, inizio=occ[0][0], fine=at,
                   quantita=f"ultimo passo alle {hm(at)}")


def _has_key(ctx: Ctx) -> bool:
    return getattr(ctx.settings, "neurograph_export_key", None) is not None


async def _export(ctx: Ctx, occ) -> Outcome:
    night = _local_date(occ[0][0], ROME)
    row = await ctx.session.get(NeurographExportNight, night)
    sent = (await ctx.session.execute(
        select(func.count(), func.coalesce(func.sum(NeurographExport.rows), 0))
        .where(NeurographExport.sent_at >= occ[0][0] - EARLY,
               NeurographExport.sent_at < ctx.night.end))).one()
    qty = f"{sent[0]} file, {_num(int(sent[1]))} righe" if sent[0] else None
    if row is not None:
        if row.outcome == "ok":
            return Outcome(OK, inizio=occ[0][0], fine=row.ran_at, quantita=qty or "nessun file nuovo")
        why = {"outage": "Sestante non raggiungibile",
               "unauthorized": "chiave rifiutata da Sestante"}.get(row.outcome, row.outcome)
        return Outcome(ERRORE, why, inizio=occ[0][0], fine=row.ran_at, quantita=qty)
    if not _has_key(ctx) and ctx.now >= occ[0][0]:
        return Outcome(SALTATO, "manca la chiave di invio a Sestante")
    return pending(ctx, occ, timedelta(hours=1), "nessun invio registrato")


async def _storico_plan(ctx: Ctx) -> Plan | None:
    raw = await ctx.app("neurograph_storico")
    on = isinstance(raw, dict) and bool(raw.get("on"))
    return Plan(at=time(1, 0), until=time(7, 0)) if on else None


async def _storico_sends(ctx: Ctx, occ) -> Outcome:
    rows = (await ctx.session.execute(
        select(StoricoSend.tipo, StoricoSend.status, StoricoSend.version, StoricoSend.rows,
               StoricoSend.sent_at)
        .where(StoricoSend.sent_at >= occ[0][0] - EARLY, StoricoSend.sent_at < ctx.night.end))).all()
    if not rows:
        if not _has_key(ctx) and ctx.now >= occ[0][0]:
            return Outcome(SALTATO, "manca la chiave di invio a Sestante")
        return pending(ctx, occ, timedelta(minutes=30), "nessun giorno inviato stanotte")
    sent = [r for r in rows if r.status in ("confirmed", "stale")]
    again = sum(1 for r in sent if r.version > 1)
    per: dict[str, int] = {}
    for r in sent:
        per[r.tipo] = per.get(r.tipo, 0) + 1
    rejected = sum(1 for r in rows if r.status == "rejected")
    failed = sum(1 for r in rows if r.status == "failed")
    qty = (("inviato 1 giorno" if len(sent) == 1 else f"inviati {_num(len(sent))} giorni") + " a Sestante"
           + (f" (di cui {_num(again)} reinviati)" if again else "")
           + (": " + " · ".join(f"{k} {_num(v)}" for k, v in sorted(per.items())) if per else "")
           + f", {_num(sum(int(r.rows) for r in sent))} righe")
    bad = []
    if rejected:
        bad.append("1 giorno rifiutato" if rejected == 1 else f"{rejected} giorni rifiutati")
    if failed:
        bad.append("1 giorno da ritentare" if failed == 1 else f"{failed} giorni da ritentare")
    esito = ERRORE if rejected or (failed and not sent) else (OK if ctx.now >= occ[0][1] else IN_CORSO)
    times = [r.sent_at for r in rows]
    return Outcome(esito, motivo=", ".join(bad) or None, inizio=_span(occ, times)[0],
                   fine=max(times), quantita=qty)


async def _raccolta(ctx: Ctx, occ) -> Outcome:
    setting = await ctx.redis_json("neurograph:raccolta:impostazioni")
    if not (isinstance(setting, dict) and setting.get("on")):
        return Outcome(NON_PREVISTO, "raccolta spenta dalla pagina Sestante")
    day = min(ctx.now, ctx.night.end).astimezone(UTC).date().isoformat()
    try:
        raw = await ctx.redis.hgetall("neurograph:raccolta:inviati:" + day) or {}
    except Exception:  # noqa: BLE001
        raw = {}
    tot = {(k.decode() if isinstance(k, bytes) else k): int(v) for k, v in raw.items()}
    last = await ctx.redis_json("neurograph:raccolta:ultimo_invio") or {}
    at = _aware(last.get("at"))
    qty = (f"{_num(tot.get('parti', 0))} parti, {_size(tot.get('byte', 0))} nel giorno UTC {day}"
           if tot else None)
    if last.get("esito") not in (None, "confirmed"):
        return Outcome(ERRORE, f"ultimo invio: {last.get('messaggio') or last.get('esito')}",
                       quantita=qty, fine=at)
    return Outcome(OK if tot else NESSUNA_TRACCIA, None if tot else "nessun invio oggi",
                   quantita=qty, fine=at)


def _backup_check(kinds: tuple[str, ...], what: str) -> Check:
    async def check(ctx: Ctx, occ) -> Outcome:
        state = await ctx.app("backup.state")
        history = state.get("history") if isinstance(state, dict) else None
        found = []
        for h in history or []:
            at = _aware(h.get("started_at")) if isinstance(h, dict) else None
            if at is not None and h.get("kind") in kinds and occ[0][0] - EARLY <= at < ctx.night.end + LATE:
                found.append((at, h))
        if not found:
            return pending(ctx, occ, timedelta(hours=1), f"nessun{what} registrato (servizio backup fermo?)")
        found.sort(key=lambda x: x[0])
        start, end = found[0][0], max(at + timedelta(seconds=float(h.get("duration_s") or 0))
                                      for at, h in found)
        errors = [h.get("error") or h.get("status") for _, h in found if h.get("status") != "ok"]
        size = sum(int(h.get("size_bytes") or 0) for _, h in found)
        return Outcome(ERRORE if errors else OK, motivo="; ".join(str(e) for e in errors)[:200] or None,
                       inizio=start, fine=end, quantita=_size(size) if size else None)
    return check


async def _snapshot_plan(ctx: Ctx) -> Plan | None:
    jobs = await ctx.worker_jobs()
    if jobs is not None and "lab istantanea" not in jobs and not await ctx.runs("lab.snapshot"):
        return None
    return Plan(at=time(23, 45), until=time(5, 0), weekdays=WEEKDAYS)


async def _news_backfill_plan(ctx: Ctx) -> Plan | None:
    from smtrading.newsllm import job as newsllm_job
    from smtrading.newsllm.settings import load_switches
    sw = await load_switches(ctx.session)
    if not (sw["modello"] and sw["recupero"]):
        return None
    return Plan(at=newsllm_job.BACKFILL_FROM, until=newsllm_job.BACKFILL_TO)


async def _news_backfill(ctx: Ctx, occ) -> Outcome:
    """The local model's backfill of the past news (smtrading.newsllm.job): its state of that night."""
    from smtrading.newsllm.settings import load_state
    st = await load_state(ctx.session)
    rec = st.get("recupero") if isinstance(st.get("recupero"), dict) else {}
    if rec.get("notte") == _local_date(occ[0][0], ROME).isoformat():
        qty = f"{_num(int(rec.get('classificate') or 0))} notizie classificate, {int(rec.get('errori') or 0)} errori"
        if rec.get("finito"):
            qty += " (recupero completato)"
        esito = OK if ctx.now >= occ[0][1] or rec.get("finito") else IN_CORSO
        return Outcome(esito, inizio=occ[0][0], fine=_aware(rec.get("ultimo_at")), quantita=qty)
    missing = ("modello locale non raggiungibile" if st.get("unreachable_since")
               else "nessuna notizia classificata stanotte")
    return pending(ctx, occ, timedelta(minutes=30), missing)


async def _lab_snapshot(ctx: Ctx, occ) -> Outcome:
    day = _local_date(occ[0][0], ROME).isoformat()
    rows = [r for r in await ctx.runs("lab.snapshot") if r.key.startswith(day + ":")]
    steps = {r.key.split(":", 1)[1] for r in rows}
    qty = ", ".join(f"{s} fatto" for s in sorted(steps)) or None
    if "fondamentali" in steps:
        inizio, fine = _span(occ, [r.ran_at for r in rows])
        return Outcome(OK, inizio=inizio, fine=fine, quantita=qty)
    out = pending(ctx, occ, timedelta(minutes=30), "fondamentali non completati entro le 05:00")
    out.quantita = qty
    return out


def worker_check(name: str) -> Check:
    """An always-on worker job: running, and not restarted after a crash during the night."""
    async def check(ctx: Ctx, occ) -> Outcome:
        jobs = await ctx.worker_jobs()
        if jobs is None:
            return Outcome(NESSUNA_TRACCIA, "stato del worker non leggibile")
        j = jobs.get(name)
        if j is None:
            return Outcome(ERRORE, "non in esecuzione")
        tick = _aware(j.get("last_tick_at"))
        qty = f"ultimo giro alle {hm(tick)}" if tick else None
        crash = _aware(j.get("last_crash_at"))
        if crash is not None and ctx.night.start <= crash < ctx.night.end:
            return Outcome(ERRORE, f"ripartito dopo un errore alle {hm(crash)}: "
                                   f"{(j.get('last_error') or '')[:120]}", quantita=qty)
        if j.get("state") == "restarting":
            return Outcome(ERRORE, "in ripartenza", quantita=qty)
        return Outcome(OK, quantita=qty)
    return check


async def _equity(ctx: Ctx, occ) -> Outcome:
    end = min(ctx.now, ctx.night.end)
    n = await ctx.session.scalar(select(func.count()).select_from(EquitySnapshot).where(
        EquitySnapshot.ts >= ctx.night.start, EquitySnapshot.ts < end))
    out = await worker_check("job scheduler")(ctx, occ)
    out.quantita = f"{_num(int(n or 0))} fotografie del valore dei portafogli"
    if out.esito == OK and not n:
        return Outcome(ERRORE, "nessuna fotografia stanotte", quantita=out.quantita)
    return out


def _guard_check(field_name: str, every: timedelta, what: str) -> Check:
    async def check(ctx: Ctx, occ) -> Outcome:
        state = await ctx.app("lab_usage_guard_state")
        at = _aware(state.get(field_name)) if isinstance(state, dict) else None
        if at is None:
            return Outcome(NESSUNA_TRACCIA, f"nessun {what} ricevuto dal PC")
        ref = min(ctx.now, ctx.night.end)
        qty = f"ultimo {what} {dmhm(at)}"
        if isinstance(state, dict) and field_name == "checked_at" and state.get("state"):
            qty += f" · ricerca notturna: {state['state']}"
        if at < ref - every * 3:
            return Outcome(ERRORE, f"fermo: l'ultimo {what} è del {dmhm(at)}", quantita=qty, fine=at)
        return Outcome(OK, quantita=qty, fine=at)
    return check


async def _no_trace(ctx: Ctx, occ) -> Outcome:
    return Outcome(NESSUNA_TRACCIA, "non lascia traccia nel portale: i suoi avvisi arrivano su Telegram")


def _n_days(rows: list[JobRun]) -> str:
    return "inviato 1 giorno" if len(rows) == 1 else f"inviati {_num(len(rows))} giorni"


# -- the catalog ------------------------------------------------------------------------------

JOBS: tuple[Job, ...] = (
    # the id stays «gemelli_usa» (the twins' row until 15/12): the rows are the Ricerca's and the Laboratorio's
    Job("gemelli_usa", "Prove di Ricerca e Laboratorio: valutazione USA", PROGRAMMA,
        "lun-ven 30 min dopo la chiusura USA (22:30)",
        "I portafogli di prova nascosti della Ricerca notturna e del Laboratorio applicano le loro regole alla "
        "giornata USA e piazzano i loro ordini simulati",
        "job_runs «twins.evaluate»",
        Plan(at=time(16, 30), tz=NEW_YORK, weekdays=WEEKDAYS), _trials_us),
    Job("lab_segnali", "Laboratorio: segnali notturni", PROGRAMMA,
        "ogni giorno 22:40 (sab-dom solo strategie con crypto)",
        "Calcola nella gabbia il segnale di ogni strategia attiva del Laboratorio",
        "job_runs «lab.nightly», tabella lab_nights",
        Plan(at=time(22, 40)), _lab_nightly),
    Job("resoconto_settimanale", "Resoconto settimanale in PDF", PROGRAMMA,
        "una volta a settimana (impostazione: venerdì 22:30)",
        "Prepara il PDF della settimana e lo manda su Telegram",
        "job_runs «telegram.weekly_report»",
        _weekly_plan, runs_check("telegram.weekly_report", grace=timedelta(hours=2),
                                 missing="resoconto non inviato"),
        off_reason="spento nelle impostazioni"),
    Job("storico_serale", "Storico prezzi: aggiornamento serale", PROGRAMMA,
        "ogni giorno dalle 22:30 finché ha finito",
        "Aggiorna le barre giornaliere di tutto il catalogo con la giornata chiusa",
        "Redis «storico:lavoro» (aggiornamento_serale)",
        Plan(at=time(22, 30), until=time(0, 30)), _storico_evening),
    Job("screener_usa", "Screener tecnico: azioni USA", PROGRAMMA,
        "lun-ven dalle 22:00 UTC (23:00) finché ha finito",
        "Ricalcola gli indicatori dello screener per le azioni USA (anche dopo la mezzanotte UTC)",
        "job_runs «market screener» (chiave giorno della seduta:us)",
        Plan(at=time(22, 0), tz=UTC, weekdays=WEEKDAYS),
        # keyed by the day of its 22:00 start even when it completes after UTC midnight;
        # about 3 300 titles at 20 a minute take some 3 hours
        runs_check("market screener", key=_utc_day_key("us"), grace=timedelta(hours=5),
                   missing="non completato")),
    Job("dati_istantanea", "Storico dati: istantanea serale", PROGRAMMA, "ogni giorno 23:15",
        "Legge macro, paura e avidità, VIX, CFTC, mercati di previsione e calendario della settimana",
        "Redis «storico:dati:lavoro» (istantanea)",
        Plan(at=time(23, 15)), _dati_snapshot),
    Job("lab_istantanea", "Laboratorio: istantanea notturna", PROGRAMMA, "lun-ven 23:45–05:00",
        "Fotografa i fondamentali delle azioni (e, se acceso, le risposte di Sestante) per la storia del Laboratorio",
        "job_runs «lab.snapshot»",
        _snapshot_plan, _lab_snapshot, off_reason="non ancora installato in questa versione"),
    Job("interessi", "Interessi del giorno", PROGRAMMA, "ogni giorno 00:00 UTC (01:00)",
        "Registra gli interessi maturati il giorno prima su liquidità e margine",
        "job_runs «interest»",
        Plan(at=time(0, 0), tz=UTC), runs_check("interest", grace=timedelta(minutes=50))),
    Job("invio_sestante", "Invio notturno a Sestante", PROGRAMMA, "ogni giorno 00:30",
        "Manda a Sestante decisioni, ordini ed esecuzioni del giorno",
        "tabelle neurograph_export_nights e neurograph_exports",
        Plan(at=time(0, 30)), _export),
    Job("storico_recupero", "Storico prezzi: recupero notturno", PROGRAMMA, "ogni giorno 00:30–07:30",
        "Riempie lo storico delle barre (giornaliere e al minuto) degli anni passati",
        "Redis «storico:lavoro» (ultima passata)",
        Plan(at=time(0, 30), until=time(7, 30)), _storico_night),
    Job("notizie_recupero", "Notizie: recupero col modello locale", PROGRAMMA, "ogni giorno 00:30–06:30",
        "Fa leggere al modello locale (GPU di casa) le notizie passate, 15 al minuto, per l'archivio e il Laboratorio",
        "app_settings «newsllm.state» (recupero della notte)",
        _news_backfill_plan, _news_backfill, off_reason="spento dalla pagina Elaborazioni GPU"),
    Job("screener_crypto", "Screener tecnico: crypto", PROGRAMMA, "ogni giorno 00:30 UTC (01:30)",
        "Ricalcola gli indicatori dello screener per le crypto",
        "job_runs «market screener» (chiave giorno:crypto)",
        Plan(at=time(0, 30), tz=UTC),
        runs_check("market screener", key=_utc_day_key("crypto"), grace=timedelta(hours=2),
                   missing="non completato")),
    Job("storico_sestante", "Storico a Sestante", PROGRAMMA, "ogni giorno 01:00–07:00",
        "Manda a Sestante i giorni dello storico (barre, prezzi, notizie, macro…) e reinvia quelli cambiati",
        "tabella storico_sends",
        _storico_plan, _storico_sends, off_reason="spento dalla pagina Sestante"),
    Job("barre1m_sestante", "Barre al minuto a Sestante", PROGRAMMA, "ogni giorno 01:00–07:00",
        "Manda a Sestante le barre al minuto dei titoli del Nasdaq-100, un giorno alla volta",
        "job_runs «neurograph barre1m» / «neurograph barre1m v2»",
        Plan(at=time(1, 0), until=time(7, 0)),
        runs_check("neurograph barre1m", "neurograph barre1m v2", grace=timedelta(minutes=30),
                   missing="nessun giorno inviato", quantity=_n_days)),
    Job("portafoglio_sestante", "Portafoglio a Sestante", PROGRAMMA, "ogni giorno 01:00–07:00",
        "Manda a Sestante valori, costi degli agenti e posizioni dei portafogli del giorno prima",
        "job_runs «neurograph portafoglio»",
        Plan(at=time(1, 0), until=time(7, 0)),
        runs_check("neurograph portafoglio", grace=timedelta(minutes=30),
                   missing="nessun giorno inviato", quantity=_n_days)),
    Job("dati_recupero", "Storico dati: recupero macro", PROGRAMMA, "ogni giorno 01:00–06:00",
        "Recupera il passato delle serie macro (FRED, BCE, Eurostat), una ogni 10 minuti",
        "Redis «storico:dati:lavoro» (recupero)",
        Plan(at=time(1, 0), until=time(6, 0)), _dati_backfill),
    Job("backup", "Backup del database", PROGRAMMA, "ogni giorno 03:30",
        "Copia il database di SMTrading e quello di Paperclip e ne verifica la leggibilità",
        "app_settings «backup.state» (storico)",
        Plan(at=time(3, 30)), _backup_check(("backup",), " backup")),
    Job("prova_ripristino", "Prova di ripristino", PROGRAMMA, "domenica 04:00",
        "Ripristina l'ultimo backup in un database di prova e controlla che sia completo",
        "app_settings «backup.state» (storico)",
        Plan(at=time(4, 0), weekdays=frozenset({6})),
        _backup_check(("restore_test",), "a prova")),
    Job("copie_mensili", "Copie mensili di tick e barre", PROGRAMMA, "il 1° del mese 04:30–05:00",
        "Copia a parte i mesi chiusi dei prezzi uno a uno e delle barre",
        "app_settings «backup.state» (storico)",
        Plan(at=time(4, 30), until=time(5, 0), monthday=1),
        _backup_check(("ticks", "bars"), "a copia")),
    Job("azioni_societarie", "Azioni societarie", PROGRAMMA, "ogni giorno 06:00 UTC (07:00)",
        "Applica dividendi e frazionamenti del giorno alle posizioni",
        "job_runs «corporate»",
        Plan(at=time(6, 0), tz=UTC), runs_check("corporate", grace=timedelta(hours=1))),
    Job("riepilogo_notte", "Riepilogo della notte su Telegram", PROGRAMMA, "ogni giorno 07:00",
        "Manda su Telegram il riepilogo di quello che è successo nella notte",
        "job_runs «telegram.digest»",
        Plan(at=time(7, 0)), runs_check("telegram.digest", grace=timedelta(minutes=50))),
    Job("resoconto_mensile", "Resoconto mensile in PDF", PROGRAMMA, "il 1° del mese 07:30",
        "Prepara il PDF del mese appena chiuso (pagina Portafogli) e avvisa su Telegram",
        "job_runs «resoconto.mensile»",
        _monthly_report_plan, runs_check("resoconto.mensile", grace=timedelta(minutes=25),
                                         missing="resoconto non preparato"),
        off_reason="spento dalla pagina Elaborazioni GPU"),
    # always on through the night
    Job("raccolta_sestante", "Raccolta dei dati per Sestante", PROGRAMMA, "sempre, ogni 5 minuti",
        "Inoltra a Sestante le risposte dei fornitori di dati appena arrivano",
        "Redis «neurograph:raccolta:inviati:<giorno>»",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=5)), _raccolta, continuo=True),
    Job("valore_portafogli", "Valore dei portafogli", PROGRAMMA, "sempre, ogni 5 minuti",
        "Fotografa il valore di ogni portafoglio (grafici, perdita giornaliera)",
        "tabella equity_snapshots",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=5)), _equity, continuo=True),
    Job("ordini_stop", "Ordini, stop e obiettivi", PROGRAMMA, "sempre",
        "Esegue gli ordini e fa scattare stop e obiettivi anche di notte (crypto)",
        "Redis «worker:jobs» (order processor)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=1)), worker_check("order processor"),
        continuo=True),
    Job("allarme_protezioni", "Allarme protezioni", PROGRAMMA, "sempre",
        "Avvisa se una posizione aperta resta senza stop",
        "Redis «worker:jobs» (protection alarm)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=1)), worker_check("protection alarm"),
        continuo=True),
    Job("sentinella_sistema", "Sentinella di sistema", PROGRAMMA, "sempre",
        "Controlla servizi, agenti e cicli e avvisa su Telegram se qualcosa si ferma",
        "Redis «worker:jobs» (system sentinel)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=1)), worker_check("system sentinel"),
        continuo=True),
    Job("regole_automatiche", "Regole automatiche (scalper)", PROGRAMMA, "sempre, a mercato aperto",
        "Esegue le regole automatiche attive: di notte solo sui simboli crypto",
        "Redis «worker:jobs» (scalper)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=1)), worker_check("scalper"),
        continuo=True),
    # the host
    Job("pc_consumo", "Lettura del consumo dell'abbonamento", PC, "ogni 10 minuti",
        "Legge la percentuale usata della settimana e delle 5 ore e la manda al portale",
        "app_settings «lab_usage_guard_state» (fetched_at)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=10)),
        _guard_check("fetched_at", timedelta(minutes=10), "consumo letto"), continuo=True),
    Job("pc_guardia", "Guardia consumo dello Sperimentatore", PC, "ogni 20 minuti (con il controllo di Claude)",
        "Sopra la soglia della settimana mette in pausa la ricerca notturna, sotto la riaccende",
        "app_settings «lab_usage_guard_state» (checked_at)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=20)),
        _guard_check("checked_at", timedelta(minutes=20), "controllo"), continuo=True),
    Job("pc_controllo", "Controllo di Claude", PC, "ogni 20 minuti (con la sessione aperta)",
        "Controlla servizi, posta di Sestante e Telegram e annota quello che trova",
        "nessuna nel portale (messaggi Telegram)",
        Plan(at=time(22), until=time(8), every=timedelta(minutes=20)), _no_trace, continuo=True),
)


async def job_rows(ctx: Ctx) -> list[dict[str, Any]]:
    out = []
    for job in JOBS:
        try:
            plan = job.plan if isinstance(job.plan, Plan) else await job.plan(ctx)
            if plan is None:
                occ: list = []
                result = Outcome(NON_PREVISTO, job.off_reason)
                nxt = None
            else:
                occ = occurrences(plan, ctx.night.start, ctx.night.end)
                result = await job.check(ctx, occ) if occ else Outcome(NON_PREVISTO, "non previsto stanotte")
                nxt = next_start(plan, ctx.now)
        except Exception as e:
            await ctx.session.rollback()
            log.warning("lavori notturni: %s not readable", job.id, exc_info=True)
            occ, nxt = [], None
            result = Outcome(NESSUNA_TRACCIA, f"traccia non leggibile: {type(e).__name__}")
        out.append(row(job.id, job.nome, job.chi, job.orario, job.cosa, job.traccia, occ, nxt,
                       result, continuo=job.continuo))
    return out


def row(id_: str, nome: str, chi: str, orario: str, cosa: str, traccia: str, occ, nxt,
        result: Outcome, *, continuo: bool = False, agente: str | None = None) -> dict[str, Any]:
    durata = None
    if result.inizio is not None and result.fine is not None and result.fine >= result.inizio:
        durata = int((result.fine - result.inizio).total_seconds())
    return {
        "id": id_, "nome": nome, "chi": chi, "agente": agente, "orario": orario, "cosa": cosa,
        "traccia": traccia, "continuo": continuo,
        "previsto": [{"inizio": s, "fine": e} for s, e in occ],
        "prossimo_avvio": nxt,
        "esito": result.esito, "motivo": result.motivo,
        "inizio": result.inizio, "fine": result.fine, "durata_s": durata,
        "quantita": result.quantita,
    }
