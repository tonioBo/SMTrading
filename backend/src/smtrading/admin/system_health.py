"""«Salute del sistema»: one read-only view of what keeps SMTrading running, with an
overall status (`ok` | `attenzione` | `problema`) and its reasons.

Every section is built from data the system already keeps, nothing is called outside:
- services: the api (answering this request: build, start), the worker heartbeat
  (Redis) and every supervised worker job (`worker.jobstate`: start, crashes, last pass;
  the scalper stopped while automatic rules are active is «attenzione»);
- market data providers: the connectors' last health check (`connectors`, written every
  5 minutes by the worker's health checks);
- quote freshness: the cached quote (Redis) of every open position's and watchlist's
  symbol against the «quota vecchia» threshold of its asset class, only while its market
  is open (a closed market's quote is old by design);
- price quality: the quote quality guard's counters (marketdata.quality, Redis): suspect
  quotes of the last hour and 24 h, the top symbols, the classifications by reason and
  provider, the symbols whose quotes are unconfirmed right now;
- provider quotas: per enabled provider, the calls of this minute, hour and UTC day
  against its budgets (marketdata.quota), and whether it is demoted;
- Paperclip: the reader state (last read, errors, isolation, tool connections in error,
  role tools not enabled in the agents' Paperclip profiles), the agent cycles of the
  day (`paperclip.cycles`) and the hand-off watchdog warnings of the day;
- Telegram: the outbox (pending, failed in the last 24 h, oldest pending);
- agent costs: today's billed spend and the month projection (`paperclip.budget`);
- MCP: the calls of the last hour that ended in an error (internal errors apart);
- backup: the record of the `backup` service (`backup.state`): the last fully ok backup
  (older than 26 h: problema), the last run and the last restore test (failed or older
  than 8 days: attenzione) and the Paperclip dump of the same run (none ok for 26 h:
  problema; not configured or the last one failed: attenzione) and the monthly copy of the
  price bars (never made, last one not ok or the last ok older than 33 days: attenzione);
- sentinel («Sentinella di sistema», `sentinel`): its open problems, last pass and the
  alerts of the week; kept out of the overall status (the sentinel alerts on it);
- version: the build id baked into the image (SMT_BUILD_ID, else SMTRADING_VERSION), the
  build time (SMT_BUILT_AT) and the api and worker start (the last deploy).

A section that cannot be read (Redis or a table) is `attenzione` with the reason, never
a failed page. The pure functions take plain values (tests use fakes)."""

import json
import logging
import os
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents.models import McpAuditLog
from smtrading.autorules.tables import ACTIVE as AUTO_RULE_ACTIVE
from smtrading.autorules.tables import AutoRule
from smtrading.backup import service as backup_service
from smtrading.common.config import get_settings
from smtrading.common.heartbeat import heartbeat_age_s
from smtrading.connectors.models import Connector
from smtrading.connectors.service import DATA_SOURCE_CONNECTORS
from smtrading.giri import vista as giri_vista
from smtrading.instruments.market_hours import market_status
from smtrading.instruments.models import Instrument
from smtrading.lab import nightly as lab_nightly
from smtrading.lab.models import LabNight
from smtrading.marketdata import quality, quota
from smtrading.marketdata.cache import read_quote_meta
from smtrading.marketdata.registry import PROVIDERS
from smtrading.paperclip import budget, cycles, model_costs, tool_sync
from smtrading.paperclip.config import load_config as load_paperclip_config
from smtrading.paperclip.config import load_state as load_paperclip_state
from smtrading.paperclip.models import AgentCostDay
from smtrading.paperclip.sessions import load_sessions
from smtrading.paperclip.watchdog import PREFIX as WATCHDOG_PREFIX
from smtrading.paperclip.watchdog import STATE_KEY as WATCHDOG_STATE_KEY
from smtrading.paperclip.watchdog_settings import watchdog_on
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.models import Position
from smtrading.risk.models import AppSetting
from smtrading.risk.settings import get_stale_threshold
from smtrading.sentinel import settings as sentinel_settings
from smtrading.telegram.config import is_ready
from smtrading.telegram.config import load_config as load_telegram_config
from smtrading.telegram.models import OutboxStatus, TelegramOutbox
from smtrading.watch.models import WatchlistItem
from smtrading.worker.jobstate import read_jobs

log = logging.getLogger(__name__)

OK, WARN, BAD, OFF = "ok", "attenzione", "problema", "spento"
_RANK = {OK: 0, OFF: 0, WARN: 1, BAD: 2}

API_STARTED_AT = time.time()  # this process (the api container) started: the last deploy

HEARTBEAT_WARN_S, HEARTBEAT_BAD_S = 30, 60
RECENT_CRASH_S = 15 * 60
# jobs that call job_tick() once per pass: their expected pass interval (s)
JOB_INTERVALS: dict[str, float] = {
    "health checks": 300, "job scheduler": 30, "paperclip reader": 300,
    "hand-off watchdog": 300, "protection alarm": 300, "goal alerts": 300,
    "telegram summaries": 30, "price quality alarm": 60, "system sentinel": 300,
    "broker tradability": 300,
    # E19 «giri semplici»: a pass every giri.job.INTERVAL_S (one query when its switch is off)
    "giri": 20,
    # the scalper service (intraday mode B): a pass per rule refresh (5 s) and per rule
    # warmed up; 30 s leaves a refresh warming many rules (REST under the shared rate
    # limit) 90 s before «attenzione», still catching a frozen loop in 1.5 min
    "scalper": 30,
    # the intraday job (modes A and B: bar closes, safety close): a pass every
    # intraday.job.TICK_S, also with both switches off everywhere (one query, then idle)
    "intraday": 15,
    # the nightly export to Sestante: a pass every neurograph.job.CHECK_S (also when off)
    "neurograph export": 300,
    # the minute bars for Sestante: a pass every neurograph.barre.CHECK_S (idle outside the night window)
    "neurograph barre1m": 300,
    # the portfolio file for Sestante: a pass every neurograph.portafoglio.CHECK_S (idle outside its window)
    "neurograph portafoglio": 300,
    # the collection for Sestante: a pass every neurograph.raccolta_job.CHECK_S; its queue over 2 GB, the disk queue
    # or a disk short of space is an `avviso` of the pass (S2, Matteo 15/12)
    "neurograph raccolta": 300,
    # the Ricerca notturna's test portfolios, judgement and morning report: a pass every ricerca.lavoro.TICK_S
    "ricerca notturna": 300,
    # the Laboratorio's trials, one hidden portfolio per strategy in trial: a pass every lab.prove_job.TICK_S
    "laboratorio prove": 300,
    # the catalog's monthly liquidity check: a pass every instruments.liquidity.CHECK_S (idle but on its day)
    "catalog liquidity": 3600,
    # the nightly signals of the Laboratorio: a pass every lab.nightly.TICK_S (idle but in the evening)
    "lab nightly": 300,
    # the lab's nightly snapshot (Yahoo fundamentals, Sestante): a pass every lab.snapshot.CHECK_S, a tick per symbol
    # while it works (idle outside the night window)
    "lab istantanea": 60,
    # the local model's news reading (smtrading.newsllm.job): a pass every CHECK_S, also with its switches off
    "notizie modello locale": 60,
    # the European sources (smtrading.fontieu.job): a pass every CHECK_S, also with its switches off
    "fonti europee": 60,
    # the digests for the agents (smtrading.newsllm.riassunti): a pass every CHECK_S, also with its switches off; a pass
    # asks the model at most PER_GIRO digests (a tick after each)
    "riassunti modello locale": 60,
    # uso 6, the official documents read by the local model (smtrading.documenti.job): a pass every CHECK_S, also
    # with its switches off; a long reading beats between the model's answers
    "documenti societari": 300,
    # the daily podcast (smtrading.podcast.job): a pass every TICK_S, but an episode takes minutes of CPU voice:
    # counted as a 5-minute job so a generation is not «late»
    "podcast": 300,
    # «umore dei social» (smtrading.umore.job): a pass every CHECK_S, also when off; a round ticks per title and per
    # post read, but a slow source can hold one title for a while: counted as a 5-minute job
    "umore social": 300,
    # the five pieces of information (smtrading.informazioni.job): a pass every CHECK_S, also off; a pass reads at
    # most a few documents (a tick after each)
    "informazioni": 300,
    # the protection of the agents from hidden instructions (smtrading.protezione.job): a pass every CHECK_S, also off
    "protezione dei testi": 60,
    # the headlines in Italian (smtrading.newsllm.traduzioni): a look every minute, also off; a question waits its turn
    # on the card (a beat while it waits): counted as a 5-minute job
    "traduzione notizie": 300,
    # the monthly report (smtrading.resoconto.job): a look every TICK_S, also off; the model's comment waits its turn
    # on the card (a beat while it waits)
    "resoconto mensile": 300,
    # the «prima dei conti» cards (smtrading.primadeiconti.job): a pass every TICK_S, also with its switches off
    "prima dei conti": 300,
    # uso n. 8, the results calls (smtrading.conferencecall.job): a pass every CHECK_S, but one call may take half an
    # hour of speech-to-text: counted as a 30-minute job
    "conference call": 1800,
    # «Sensori del PC» (smtrading.sensoripc.job): one GET of the PC's sensors every CHECK_S (a minute)
    "sensori pc": 60,
    # review 15/12, the loops that move real money (CRITICAL_JOBS: «problema» when late). Generous intervals: a pass
    # with broker calls may take a while, a stalled loop is still red within minutes.
    # order processor: a pass per sweep (every second), skipped while one evaluation of the ticks hangs
    "order processor": 60,
    # the live monitor: a pass every LIVE_MONITOR_TICK_S (5 s) while it holds its lock
    "live monitor": 60,
    # broker sync: a pass every SYNC_INTERVAL_S (2 s) while it holds its lock
    "broker sync": 60,
    # the stream manager: a pass per reconcile (every 5 s), owner of the stream or standing by
    "stream manager": 60,
    # the Telegram sender: a pass per tick (every second) while it holds its lock
    "telegram sender": 60,
    # the Telegram planner: a pass per batch (every second or so)
    "telegram planner": 60,
    # the alert evaluator: a pass per sweep (every 5 s)
    "alert evaluator": 60,
    # the broker reconciliation: a pass every reconciliation.job.TICK_S (60 s); a due run reads every link
    "broker reconciliation": 600,
}
# a late pass of these is «problema», not «attenzione»: orders, stops, real accounts, the Telegram messages
CRITICAL_JOBS = frozenset({"order processor", "live monitor", "broker sync", "stream manager", "telegram sender",
                           "telegram planner", "broker reconciliation", "alert evaluator"})
SCALPER = "scalper"
LATE_FACTOR = 3  # a pass later than 3 intervals is late
GATED_JOBS = ("protection alarm", "goal alerts", "plan closer", "pre-open check",
              "hand-off watchdog", "weekly report", "system sentinel", "giri",
              "broker tradability", "scalper", "intraday", "neurograph export", "neurograph barre1m",
              "neurograph portafoglio", "neurograph raccolta", "ricerca notturna", "laboratorio prove",
              "catalog liquidity",
              "lab nightly", "lab istantanea", "notizie modello locale", "fonti europee", "riassunti modello locale",
              "documenti societari", "podcast", "umore social", "prima dei conti", "conference call", "informazioni",
              "protezione dei testi", "traduzione notizie", "resoconto mensile",
              "sensori pc")
GATE_GRACE_S = 15 * 60  # the gated jobs may wait for the startup gate this long
CONNECTOR_CHECK_LATE_S = 15 * 60
PAPERCLIP_LATE_S = 15 * 60
OUTBOX_WARN_S, OUTBOX_BAD_S = 10 * 60, 60 * 60
MCP_WINDOW = timedelta(hours=1)
MCP_ERROR_SHARE = Decimal("0.5")  # agent-side errors only matter when most calls fail
MCP_MIN_CALLS = 10
BACKUP_BAD_AGE_S = 26 * 3600
RESTORE_WARN_AGE_S = 8 * 86400
BARS_WARN_AGE_S = 33 * 86400  # the monthly bars copy: one a month, a couple of days of slack


def worst(statuses: Iterable[str]) -> str:
    out = OK
    for s in statuses:
        if _RANK.get(s, 0) > _RANK[out]:
            out = s
    return out


def _section(status: str, summary: str, reasons: list[str] | None = None,
             **data: Any) -> dict[str, Any]:
    return {"status": status, "summary": summary, "reasons": reasons or [], **data}


def _unreadable(what: str, exc: BaseException) -> dict[str, Any]:
    log.warning("system health: %s unreadable", what, exc_info=exc)
    return _section(WARN, f"{what}: dati non leggibili", [f"{what}: dati non leggibili"])


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).isoformat() if ts else None


def _ago(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h".replace(".", ",")


# -- services ---------------------------------------------------------------------------

def _stopped_note(name: str, active_auto_rules: int) -> tuple[str, str]:
    """A job stopped on purpose is fine, except the scalper with active automatic rules
    (their entries and time exits wait for it)."""
    if name != SCALPER or active_auto_rules <= 0:
        return OK, "fermato"
    what = ("1 regola automatica attiva" if active_auto_rules == 1
            else f"{active_auto_rules} regole automatiche attive")
    return WARN, f"fermato con {what}"


def job_rows(jobs: dict[str, dict[str, Any]], worker_started: float | None, now: float,
             *, active_auto_rules: int = 0) -> list[dict[str, Any]]:
    rows = []
    for name in sorted(jobs):
        j = jobs[name]
        status, note = OK, None
        crash_at = j.get("last_crash_at")
        tick_at = j.get("last_tick_at")
        interval = JOB_INTERVALS.get(name)
        if j.get("state") == "stopped":
            status, note = _stopped_note(name, active_auto_rules)
        elif j.get("state") == "restarting":
            status, note = BAD, "si sta riavviando dopo un errore"
        elif crash_at and now - crash_at < RECENT_CRASH_S:
            status, note = WARN, f"errore {_ago(now - crash_at)} fa, ripartito"
        elif interval and tick_at and now - tick_at > LATE_FACTOR * interval:
            if name in CRITICAL_JOBS:
                status, note = BAD, f"fermo: ultimo giro {_ago(now - tick_at)} fa"
            else:
                status, note = WARN, f"ultimo giro {_ago(now - tick_at)} fa"
        elif interval and not tick_at and j.get("started_at"):
            waited = now - j["started_at"]
            grace = LATE_FACTOR * interval + (GATE_GRACE_S if name in GATED_JOBS else 0)
            if waited > grace:
                status, note = (BAD if name in CRITICAL_JOBS else WARN), f"nessun giro da {_ago(waited)}"
        info = j.get("info")
        if status != BAD and isinstance(info, dict) and isinstance(info.get("errore"), str) and info["errore"]:
            status, note = BAD, info["errore"][:300]  # data lost by the pass (M2, Matteo 16/12)
        elif status == OK and isinstance(info, dict) and isinstance(info.get("avviso"), str) and info["avviso"]:
            status, note = WARN, info["avviso"][:300]  # a problem the job reported with its pass
        rows.append({"name": name, "status": status, "note": note,
                     "started_at": _iso(j.get("started_at")),
                     "last_tick_at": _iso(tick_at), "interval_s": interval,
                     "crashes": int(j.get("crashes") or 0),
                     "last_crash_at": _iso(crash_at), "last_error": j.get("last_error"),
                     "info": j.get("info")})
    return rows


async def services_section(redis, now: float,
                           active_auto_rules: Callable[[], Awaitable[int]] | None = None
                           ) -> dict[str, Any]:
    """`active_auto_rules` is asked only when the scalper's row says it was stopped (no
    query otherwise: the everyday case, and every case with mode B never used)."""
    reasons: list[str] = []
    try:
        age = await heartbeat_age_s(redis)
    except Exception as e:  # noqa: BLE001
        return _unreadable("Worker", e)
    if age is None or age > HEARTBEAT_BAD_S:
        status = BAD
        reasons.append("worker fermo: nessun battito" if age is None
                       else f"worker fermo: ultimo battito {_ago(age)} fa")
    elif age > HEARTBEAT_WARN_S:
        status = WARN
        reasons.append(f"worker lento: ultimo battito {_ago(age)} fa")
    else:
        status = OK
    try:
        worker_started, jobs = await read_jobs(redis)
    except Exception as e:
        log.warning("system health: worker jobs unreadable", exc_info=e)
        worker_started, jobs = None, {}
    active = 0
    if active_auto_rules is not None and (jobs.get(SCALPER) or {}).get("state") == "stopped":
        try:
            active = await active_auto_rules()
        except Exception as e:
            log.warning("system health: active automatic rules unreadable", exc_info=e)
    rows = job_rows(jobs, worker_started, now, active_auto_rules=active)
    for r in rows:
        if r["status"] != OK:
            reasons.append(f"{r['name']}: {r['note']}")
    status = worst([status, *(r["status"] for r in rows)])
    summary = ("Tutti i servizi rispondono" if status == OK else reasons[0])
    return _section(status, summary, reasons, heartbeat_age_s=age,
                    worker_started_at=_iso(worker_started), jobs=rows)


# -- market data ------------------------------------------------------------------------

def provider_rows(connectors: list[Connector], now: datetime) -> list[dict[str, Any]]:
    """The market-data providers (the free data sources are not: they are read on demand,
    never by the periodic health check, and have their own «Fonti dati» node)."""
    rows = []
    for c in connectors:
        if not c.enabled or c.name in DATA_SOURCE_CONNECTORS:
            continue
        checked = c.last_checked_at
        late = checked is None or (now - checked).total_seconds() > CONNECTOR_CHECK_LATE_S
        status = WARN if c.health_status == "error" or (late and c.health_status != "limited") else OK
        rows.append({"name": c.name, "status": status, "health": c.health_status,
                     "last_error": c.last_error,
                     "last_checked_at": checked.isoformat() if checked else None})
    return rows


async def providers_section(session: AsyncSession, now: datetime) -> dict[str, Any]:
    rows = provider_rows(list(await session.scalars(select(Connector).order_by(Connector.name))),
                         now)
    if not rows:
        return _section(BAD, "Nessun fornitore di dati attivo",
                        ["nessun fornitore di dati di mercato attivo"], providers=[])
    failing = [r for r in rows if r["health"] == "error"]
    late = [r for r in rows if r["status"] == WARN and r["health"] != "error"]
    reasons = [f"{r['name']}: {r['last_error'] or 'controllo non riuscito'}" for r in failing]
    reasons += [f"{r['name']}: controllo non recente" for r in late if r["health"] != "limited"]
    status = BAD if len(failing) == len(rows) else worst(r["status"] for r in rows)
    summary = (f"{len(rows)} fornitori attivi, tutti ok" if status == OK
               else f"{len(failing)} su {len(rows)} fornitori in errore" if failing
               else reasons[0])
    return _section(status, summary, reasons, providers=rows)


def quote_freshness(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`items`: {symbol, asset_class, open (market), age_s (None = no quote), threshold_s}
    → per asset class: symbols, fresh, stale (market open, older than the threshold or
    missing), closed (market closed), and the stale symbols."""
    by: dict[str, dict[str, Any]] = {}
    for it in items:
        row = by.setdefault(it["asset_class"], {"asset_class": it["asset_class"], "symbols": 0,
                                                "fresh": 0, "stale": 0, "closed": 0,
                                                "threshold_s": it["threshold_s"],
                                                "stale_symbols": []})
        row["symbols"] += 1
        if not it["open"]:
            row["closed"] += 1
        elif it["age_s"] is None or it["age_s"] > it["threshold_s"]:
            row["stale"] += 1
            row["stale_symbols"].append(it["symbol"])
        else:
            row["fresh"] += 1
    return [by[k] for k in sorted(by)]


async def _symbols(session: AsyncSession) -> list[Instrument]:
    positions = select(Position.symbol).join(Portfolio, Portfolio.id == Position.portfolio_id) \
        .where(Position.qty != 0, Portfolio.status != PortfolioStatus.archived)
    watched = select(WatchlistItem.symbol)
    symbols = set(await session.scalars(positions)) | set(await session.scalars(watched))
    if not symbols:
        return []
    return list(await session.scalars(select(Instrument).where(Instrument.symbol.in_(symbols))
                                      .order_by(Instrument.symbol)))


async def quotes_section(session: AsyncSession, redis, now: datetime) -> dict[str, Any]:
    items = []
    thresholds: dict[str, int] = {}
    for instr in await _symbols(session):
        cls = str(instr.asset_class)
        if cls not in thresholds:
            thresholds[cls] = await get_stale_threshold(session, cls)
        try:
            is_open = market_status(instr.market, now).is_open
        except Exception:  # noqa: BLE001 - an unknown market: judged as open
            is_open = True
        meta = await read_quote_meta(redis, instr.symbol)
        age = (now - meta[1]).total_seconds() if meta else None
        items.append({"symbol": instr.symbol, "asset_class": cls, "open": is_open,
                      "age_s": age, "threshold_s": thresholds[cls]})
    rows = quote_freshness(items)
    stale = sum(r["stale"] for r in rows)
    reasons = [f"{r['stale']} quotazioni vecchie ({r['asset_class']}): "
               f"{', '.join(r['stale_symbols'][:5])}" for r in rows if r["stale"]]
    if not items:
        return _section(OK, "Nessun simbolo in posizioni o liste", classes=[])
    status = WARN if stale else OK
    summary = (f"{len(items)} simboli, quotazioni aggiornate" if not stale
               else f"{stale} quotazioni vecchie su {len(items)} simboli")
    return _section(status, summary, reasons, classes=rows)


# -- price quality and provider quotas --------------------------------------------------

REASON_LABELS = {quality.WIDE_SPREAD: "spread ampio", quality.JUMP: "salto improvviso",
                 quality.DISAGREE: "fonti in disaccordo", quality.STALE: "quotazione vecchia"}
TOP_SYMBOLS = 5


def price_quality_section(events: dict[tuple[str, str, str], int],
                          suspects: list[tuple[float, str, str, str]],
                          running: dict[str, float], now: float) -> dict[str, Any]:
    """`events`: (provider, symbol, reason) -> count (24 h); `suspects`: (epoch, provider,
    symbol, reason) of the suspect quotes (24 h); `running`: symbol -> start of its current
    suspect run. Attention when a run lasts more than SUSPECT_ALERT_AFTER_S."""
    last_hour = [x for x in suspects if now - x[0] <= 3600]
    top = Counter(x[2] for x in suspects).most_common(TOP_SYMBOLS)
    by_reason = Counter()
    by_provider: dict[str, Counter] = {}
    for (provider, _, reason), n in events.items():
        by_reason[reason] += n
        by_provider.setdefault(provider, Counter())[reason] += n
    current = [{"symbol": sym, "since": _iso(start), "age_s": round(now - start)}
               for sym, start in sorted(running.items())]
    late = [c for c in current if c["age_s"] > quality.SUSPECT_ALERT_AFTER_S]
    reasons = [f"{c['symbol']}: prezzo non confermato da {_ago(c['age_s'])}" for c in late]
    status = WARN if late else OK
    if late:
        summary = reasons[0]
    elif current:
        summary = f"{len(current)} simboli con prezzo da verificare ora"
    elif suspects:
        summary = (f"{len(last_hour)} quotazioni sospette nell'ultima ora, "
                   f"{len(suspects)} nelle 24 ore")
    else:
        summary = "Nessuna quotazione sospetta nelle 24 ore"
    return _section(
        status, summary, reasons, suspects_1h=len(last_hour), suspects_24h=len(suspects),
        top_symbols=[{"symbol": sym, "count": n} for sym, n in top],
        by_reason=[{"reason": r, "label": REASON_LABELS.get(r, r), "count": n}
                   for r, n in sorted(by_reason.items(), key=lambda kv: (-kv[1], kv[0]))],
        by_provider=[{"provider": p, "counts": dict(sorted(c.items()))}
                     for p, c in sorted(by_provider.items())],
        current=current)


async def price_quality(redis, now: datetime) -> dict[str, Any]:
    ts = now.timestamp()
    events = await quality.read_events(redis, ts)
    suspects = await quality.read_suspects(redis, ts)
    running = await quality.suspect_since(redis, sorted({x[2] for x in suspects}))
    return price_quality_section(events, suspects, running, ts)


def _demoted_text(name: str, q: dict[str, Any]) -> str:
    if q.get("exhausted"):
        return f"{name}: quota giornaliera esaurita, non viene più chiamato fino al reset"
    if q["demoted_reason"] == quota.QUOTA_429:
        return f"{name}: ha risposto 429 (quota esaurita), usato per ultimo fino al reset"
    unit = "giornaliera" if q["demoted_reason"] == quota.DAY else "oraria"
    pct = q["pct_day"] if q["demoted_reason"] == quota.DAY else q["pct_hour"]
    return f"{name}: quota {unit} al {pct:g}%, usato per ultimo fino al reset"


def quotas_section(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """`rows`: {name, quota (quota.usage_dto)} of the enabled providers."""
    demoted = [r for r in rows if r["quota"]["demoted"]]
    reasons = [_demoted_text(r["name"], r["quota"]) for r in demoted]
    status = WARN if demoted else OK
    summary = (reasons[0] if demoted else
               f"{len(rows)} fornitori entro la quota" if rows else "Nessun fornitore attivo")
    return _section(status, summary, reasons, providers=rows, note=quota.NOTE)


async def quota_rows(session: AsyncSession, redis, now: datetime) -> list[dict[str, Any]]:
    """The enabled, registered connectors with their quota block."""
    connectors = [c for c in await session.scalars(select(Connector).order_by(Connector.name))
                  if c.enabled and c.name in PROVIDERS]
    overrides = await quota.load_overrides(session)
    used = await quota.usage(redis, [c.name for c in connectors], now)
    return [{"name": c.name, "quota": quota.usage_dto(
        quota.budget_of(PROVIDERS[c.name], c.rate_limit_per_min, overrides.get(c.name)),
        used.get(c.name), now)} for c in connectors]


async def quotas(session: AsyncSession, redis, now: datetime) -> dict[str, Any]:
    return quotas_section(await quota_rows(session, redis, now))


# -- Paperclip --------------------------------------------------------------------------

def smmesh_section(conn: Any, *, has_key: bool, errore: str | None = None) -> dict[str, Any]:
    """The GPU's bus (SMMesh, connector `smmesh`): off (the local model on llama-swap as before), on with settings
    that cannot be used (`errore`: not decryptable, no project's key; the requests stop, never llama-swap), on with an error written by the local model's requests and status reads or by the connector's test
    (the key refused, 401/403; «nodo SMMesh non raggiungibile: richieste in attesa»; «nessun nodo disponibile per
    <modello>»: the requests wait, never llama-swap; back to ok at the node's first answer), or on. Never BAD: the
    local model waits, the trading is not touched."""
    if conn is None or not conn.enabled:
        return _section(OFF, "Bus della scheda (SMMesh) spento: il modello locale usa llama-swap", enabled=False)
    if errore is not None:  # on, settings unusable (M1): the requests stop, never llama-swap
        return _section(WARN, errore, [errore], enabled=True, last_error=conn.last_error)
    if not has_key:
        from smtrading import smmesh

        msg = smmesh.CONFIG_SENZA_CHIAVE
        return _section(WARN, msg, [msg], enabled=True)
    if conn.health_status == "error":
        err = str(conn.last_error or "errore")
        msg = err if "SMMesh" in err else f"SMMesh: {err}"
        return _section(WARN, msg, [msg], enabled=True, last_error=conn.last_error)
    return _section(OK, "Bus della scheda (SMMesh) acceso", enabled=True)


async def _smmesh(session: AsyncSession) -> dict[str, Any]:
    from smtrading import smmesh

    conn = await session.get(Connector, smmesh.CONNECTOR)
    mesh, errore = await smmesh.carica(session) if conn is not None and conn.enabled else (None, None)
    return smmesh_section(conn, has_key=mesh is not None, errore=errore)


def paperclip_reader_section(enabled: bool, state: dict[str, Any], now: datetime,
                             connection_errors: list[str] | None = None,
                             tools_missing: dict[str, list[str]] | None = None
                             ) -> dict[str, Any]:
    if not enabled:
        return _section(OFF, "Lettura di Paperclip disattivata", reader={"enabled": False})
    reasons = []
    errors = int(state.get("consecutive_errors") or 0)
    last_ok = state.get("last_ok_at")
    last_ok_dt = datetime.fromisoformat(last_ok) if last_ok else None
    status = OK
    if errors >= 3:
        status = BAD
        reasons.append(f"Paperclip non raggiungibile da {errors} letture: "
                       f"{state.get('last_error') or ''}".rstrip(": "))
    elif errors:
        status = WARN
        reasons.append(f"ultima lettura di Paperclip non riuscita: {state.get('last_error')}")
    if last_ok_dt is None:
        status = worst([status, WARN])
        reasons.append("Paperclip mai letto")
    elif (now - last_ok_dt).total_seconds() > PAPERCLIP_LATE_S and errors == 0:
        status = worst([status, WARN])
        reasons.append(f"ultima lettura di Paperclip {_ago((now - last_ok_dt).total_seconds())} fa")
    if state.get("isolation") == "changed":
        status = BAD
        reasons.append("regole di isolamento cambiate")
    if connection_errors:  # the agents do not see the tools of that connection
        status = BAD
        reasons.extend(connection_errors)
    if tools_missing:
        status = worst([status, WARN])
        reasons.extend(f"{name}: {len(tools)} strumenti del ruolo non abilitati in Paperclip "
                       f"({', '.join(tools[:8])}{'…' if len(tools) > 8 else ''})"
                       for name, tools in sorted(tools_missing.items()))
    summary = "Lettura regolare" if status == OK else reasons[0]
    return _section(status, summary, reasons, reader={
        "enabled": True, "last_ok_at": last_ok, "last_error": state.get("last_error"),
        "consecutive_errors": errors, "isolation": state.get("isolation")})


def cycles_section(enabled: bool, view: dict[str, Any]) -> dict[str, Any]:
    if not enabled:
        return _section(OFF, "Lettura di Paperclip disattivata", cycles=view)
    reasons = []
    status = OK
    if view.get("error"):
        status = WARN
        reasons.append(f"routine di Paperclip non lette: {view['error']}")
    if view.get("read_at") is None and not view.get("error"):
        status = WARN
        reasons.append("routine di Paperclip non ancora lette")
    if view.get("missing"):
        status = WARN
        reasons.append(f"{view['missing']} cicli agenti attesi e non partiti oggi")
    if view.get("invalid_cron"):
        reasons.append(f"orario non interpretato: {', '.join(view['invalid_cron'])}")
    summary = (f"{view.get('done', 0)} cicli partiti su {view.get('expected', 0)} attesi "
               f"finora ({view.get('day_total', 0)} nella giornata)")
    if view.get("skipped"):
        summary += f", {view['skipped']} saltati dal controllo (niente da decidere)"
    return _section(status, summary, reasons, cycles=view)


def watchdog_section(on: bool, warnings: list[dict[str, Any]]) -> dict[str, Any]:
    if not on:
        return _section(OFF, "Controllo dei passaggi disattivato", warnings=[])
    if not warnings:
        return _section(OK, "Nessun passaggio mancante oggi", warnings=[])
    return _section(WARN, f"{len(warnings)} passaggi mancanti oggi",
                    [w["text"] for w in warnings[:5]], warnings=warnings)


# -- Telegram ---------------------------------------------------------------------------

def outbox_section(ready: bool, paused: bool, pending: int, oldest_pending: datetime | None,
                   failed_24h: int, now: datetime) -> dict[str, Any]:
    age = (now - oldest_pending).total_seconds() if oldest_pending else None
    data = {"pending": pending, "failed_24h": failed_24h, "paused": paused,
            "oldest_pending_at": oldest_pending.isoformat() if oldest_pending else None,
            "oldest_pending_age_s": age, "configured": ready}
    if not ready:
        return _section(OFF, "Telegram non configurato o disattivato", **data)
    reasons = []
    status = OK
    if age is not None and age > OUTBOX_BAD_S:
        status = BAD
        reasons.append(f"messaggi Telegram fermi da {_ago(age)}")
    elif age is not None and age > OUTBOX_WARN_S:
        status = WARN
        reasons.append(f"messaggi Telegram in attesa da {_ago(age)}")
    if failed_24h:
        status = worst([status, WARN])
        reasons.append(f"{failed_24h} messaggi Telegram non inviati nelle ultime 24 ore")
    if paused:
        reasons.append("invio Telegram in pausa")
    summary = (f"{pending} in coda, nessun errore" if status == OK and not paused
               else reasons[0])
    return _section(status, summary, reasons, **data)


# -- costs ------------------------------------------------------------------------------

def costs_section(today_usd: Decimal, month: dict[str, Any]) -> dict[str, Any]:
    reasons = []
    status = OK
    budget_usd = month.get("budget_usd")
    if budget_usd is not None:
        if month["spent_usd"] >= budget_usd:
            status = BAD
            reasons.append(f"budget mensile superato: {month['spent_usd']} $ su {budget_usd} $")
        elif (month["days_elapsed"] >= budget.PROJECTION_MIN_DAYS
              and month["projected_usd"] > budget_usd):
            status = WARN
            reasons.append(f"a questo ritmo il mese chiude a {month['projected_usd']} $, "
                           f"oltre il budget di {budget_usd} $")
    summary = (f"Oggi {today_usd.quantize(budget.CENT)} $, proiezione del mese "
               f"{month['projected_usd']} $")
    return _section(status, summary, reasons, today_usd=today_usd.quantize(budget.CENT),
                    month=month)


# -- MCP --------------------------------------------------------------------------------

def mcp_section(outcomes: list[str]) -> dict[str, Any]:
    total = len(outcomes)
    errors = [o for o in outcomes if o != "ok"]
    internal = sum(1 for o in errors if o == "INTERNAL")
    by_code = Counter(errors).most_common(5)
    data = {"calls": total, "errors": len(errors), "internal": internal,
            "by_code": [{"code": c, "count": n} for c, n in by_code]}
    reasons = []
    status = OK
    if internal:
        status = WARN
        reasons.append(f"{internal} errori interni MCP nell'ultima ora")
    if total >= MCP_MIN_CALLS and Decimal(len(errors)) / total > MCP_ERROR_SHARE:
        status = WARN
        reasons.append(f"{len(errors)} chiamate MCP su {total} in errore nell'ultima ora")
    summary = (f"{total} chiamate nell'ultima ora, {len(errors)} in errore" if total
               else "Nessuna chiamata nell'ultima ora")
    return _section(status, summary, reasons, **data)


# -- backup -----------------------------------------------------------------------------

def _age_s(iso: str | None, now: datetime) -> float | None:
    if not iso:
        return None
    try:
        return (now - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def backup_section(state: dict[str, Any], now: datetime) -> dict[str, Any]:
    last = state.get("last_backup") or None
    restore = state.get("last_restore_test") or None
    ok_age = _age_s(state.get("last_ok_at"), now)
    restore_age = _age_s(restore.get("finished_at") if restore else None, now)
    data = {"last_ok_at": state.get("last_ok_at"), "last_ok_name": state.get("last_ok_name"),
            "last_ok_age_s": ok_age, "last_backup": last, "last_restore_test": restore,
            "restore_age_s": restore_age,
            "destinations": [{"dir": d.get("dir"), "files": len(d.get("files") or []),
                              "error": d.get("error")}
                             for d in state.get("destinations") or []]}
    reasons: list[str] = []
    status = OK
    if ok_age is None:
        status = BAD
        reasons.append("nessun backup automatico riuscito registrato")
    elif ok_age > BACKUP_BAD_AGE_S:
        status = BAD
        reasons.append(f"ultimo backup riuscito {_ago(ok_age)} fa")
    if last and last.get("status") != backup_service.OK and (
            ok_age is None or last.get("started_at", "") > (state.get("last_ok_at") or "")):
        status = worst([status, WARN])
        reasons.append(f"ultimo backup {last.get('status')}: {last.get('error') or ''}"
                       .rstrip(": "))
    if restore is None:
        status = worst([status, WARN])
        reasons.append("prova di ripristino mai eseguita")
    elif restore.get("status") != backup_service.OK:
        status = worst([status, WARN])
        reasons.append(f"prova di ripristino non riuscita: {restore.get('error') or ''}"
                       .rstrip(": "))
    elif restore_age is not None and restore_age > RESTORE_WARN_AGE_S:
        status = worst([status, WARN])
        reasons.append(f"ultima prova di ripristino {_ago(restore_age)} fa")
    pc_status, pc_reasons = _paperclip_backup(state, last, now, data)
    status = worst([status, pc_status])
    reasons += pc_reasons
    bars_status, bars_reasons = _bars_backup(state, now, data)
    status = worst([status, bars_status])
    reasons += bars_reasons
    prune = state.get("last_ticks_prune") or None
    data["ticks_prune"] = prune
    if prune and (prune.get("skipped") or prune.get("error")):
        status = worst([status, WARN])
        what = "; ".join(f"{x.get('name')} ({x.get('reason')})" for x in prune.get("skipped") or [])
        reasons.append(f"price_ticks: mesi vecchi non tolti dal database: {what or prune.get('error')}"[:500])
    summary = (f"Ultimo backup {_ago(ok_age)} fa (con Paperclip), prova di ripristino riuscita"
               if status == OK else reasons[0])
    return _section(status, summary, reasons, **data)


def _paperclip_backup(state: dict[str, Any], last: dict[str, Any] | None, now: datetime,
                      data: dict[str, Any]) -> tuple[str, list[str]]:
    """Paperclip's database in the nightly backup: none ok for 26 h is a problema (once a
    run has tried it), not configured or the last attempt failed is attenzione."""
    pc_last = (last or {}).get("paperclip")
    ok_age = _age_s(state.get("last_paperclip_ok_at"), now)
    data.update(paperclip_last_ok_at=state.get("last_paperclip_ok_at"),
                paperclip_last_ok_name=state.get("last_paperclip_ok_name"),
                paperclip_last_ok_age_s=ok_age, paperclip_last=pc_last)
    if not pc_last:  # no run since the Paperclip step exists
        return (WARN, ["backup di Paperclip non ancora eseguito"]) if ok_age is None else (OK, [])
    if pc_last.get("status") == backup_service.NOT_CONFIGURED:
        return WARN, ["backup di Paperclip non configurato (servizio paperclip-db)"]
    status, reasons = OK, []
    if ok_age is None:
        status = BAD
        reasons.append("nessun backup di Paperclip riuscito registrato")
    elif ok_age > BACKUP_BAD_AGE_S:
        status = BAD
        reasons.append(f"ultimo backup di Paperclip riuscito {_ago(ok_age)} fa")
    if pc_last.get("status") != backup_service.OK:
        status = worst([status, WARN])
        reasons.append(f"ultimo backup di Paperclip {pc_last.get('status')}: "
                       f"{pc_last.get('error') or ''}".rstrip(": "))
    return status, reasons


def _bars_backup(state: dict[str, Any], now: datetime, data: dict[str, Any]) -> tuple[str, list[str]]:
    """The monthly copy of the price bars (left out of the nightly dump): never made, last not ok, or the last ok
    older than BARS_WARN_AGE_S is attenzione (the nightly backup still holds everything else)."""
    last = state.get("last_bars") or None
    ok_age = _age_s(state.get("last_bars_ok_at"), now)
    data.update(bars_last_ok_at=state.get("last_bars_ok_at"), bars_last_ok_name=state.get("last_bars_ok_name"),
                bars_last_ok_age_s=ok_age,
                bars_last=({k: last.get(k) for k in ("status", "name", "size_bytes", "error", "started_at",
                                                     "duration_s")} if last else None),
                bars_destinations=[{"dir": d.get("dir"), "files": len(d.get("files") or []),
                                    "size_bytes": sum((f.get("size_bytes") or 0) for f in d.get("files") or []),
                                    "error": d.get("error")} for d in state.get("bars_destinations") or []])
    if last is None:
        return WARN, ["copia mensile delle candele non ancora eseguita"]
    reasons = []
    if last.get("status") != backup_service.OK:
        reasons.append(f"ultimo backup mensile delle candele {last.get('status')}: {last.get('error') or ''}"
                       .rstrip(": "))
    if ok_age is None:
        reasons.append("nessuna copia mensile delle candele riuscita registrata")
    elif ok_age > BARS_WARN_AGE_S:
        reasons.append(f"ultima copia mensile delle candele riuscita {_ago(ok_age)} fa")
    return (WARN if reasons else OK), reasons


async def _backup(session: AsyncSession, now: datetime) -> dict[str, Any]:
    return backup_section(await backup_service.load_state(session), now)


# -- the Laboratorio ---------------------------------------------------------------------

def lab_section(last_night: list[tuple[str, date, str, str | None]],
                last_error: tuple[str, date, str | None] | None,
                queue: dict[str, Any] | None, due: date | None = None) -> dict[str, Any]:
    """The nightly lab signals: `last_night` the (ref, day, status, message) of the newest night,
    `last_error` the newest night in error, `queue` what the worker published (job folders
    waiting for the cage; None: not published). The cage is up unless the last night found it
    down; a cage down or a code error last night is attenzione (no signals for those
    strategies; open positions keep their protections). `due` is the newest night that should
    exist (None: no strategy expects one); a newest night older than it is attenzione too."""
    day = max((d for _, d, _, _ in last_night), default=None)
    down = [r for r, _, st, _ in last_night if st == lab_nightly.GABBIA]
    errors = [r for r, _, st, _ in last_night if st == lab_nightly.ERROR]
    data = {"last_night": day.isoformat() if day else None,
            "cage_up": None if day is None else not down,
            "strategies": len(last_night),
            "queued_jobs": (queue or {}).get("queued"),
            "last_error": None if last_error is None else {
                "ref": last_error[0], "day": last_error[1].isoformat(),
                "message": last_error[2]}}
    if day is None:
        return _section(OK, "Nessuna notte del Laboratorio ancora", **data)
    reasons = []
    if due is not None and day < due:
        reasons.append(f"Laboratorio: nessuna notte dopo quella del {day:%d/%m} (attesa quella "
                       f"del {due:%d/%m}): i segnali sono fermi")
    if down:
        reasons.append(f"Laboratorio: gabbia ferma nella notte del {day:%d/%m}, nessun segnale "
                       f"per {', '.join(down)}")
    if errors:
        reasons.append(f"Laboratorio: codice in errore nella notte del {day:%d/%m}: "
                       f"{', '.join(errors)}")
    if reasons:
        return _section(WARN, reasons[0], reasons, **data)
    n = len(last_night)
    return _section(OK, f"Segnali di {n} {'strategia' if n == 1 else 'strategie'} calcolati "
                        f"nella notte del {day:%d/%m}", **data)


async def lab_health(session: AsyncSession, redis) -> dict[str, Any]:
    newest = await session.scalar(select(func.max(LabNight.day)))
    rows = [] if newest is None else [
        (n.ref, n.day, n.status, n.message) for n in await session.scalars(
            select(LabNight).where(LabNight.day == newest).order_by(LabNight.ref))]
    err = (await session.execute(
        select(LabNight.ref, LabNight.day, LabNight.message)
        .where(LabNight.status == lab_nightly.ERROR)
        .order_by(LabNight.day.desc(), LabNight.ref).limit(1))).first()
    queue = None
    try:
        raw = await redis.get(lab_nightly.QUEUE_KEY)
        queue = json.loads(raw) if raw else None
    except Exception:
        log.debug("lab queue unreadable", exc_info=True)
    return lab_section(rows, tuple(err) if err else None,
                       queue if isinstance(queue, dict) else None,
                       await _lab_due(session, datetime.now(UTC)))


async def _lab_due(session: AsyncSession, now: datetime) -> date | None:
    """The newest night the active lab strategies (active before it) should have had."""
    from smtrading.lab.lifecycle import lab_lifecycle
    from smtrading.lab.models import LabStrategy
    today = lab_nightly.night_day(now)
    active = {r: st for r, st in (await lab_lifecycle(session)).items() if st.active}
    if not active:
        return None
    universes = {ls.ref: [str(x).upper() for x in (ls.declaration or {}).get("universe") or []]
                 for ls in await session.scalars(
                     select(LabStrategy).where(LabStrategy.ref.in_(list(active))))}
    crypto = await lab_nightly.crypto_symbols(session, (x for u in universes.values() for x in u))
    dues = []
    for ref, universe in universes.items():
        due = lab_nightly.last_due_night(today, has_crypto=bool(set(universe) & crypto))
        if active[ref].since.astimezone(lab_nightly.ROME).date() < due:
            dues.append(due)
    return max(dues, default=None)


# -- version ----------------------------------------------------------------------------

def version_info(worker_started_at: str | None) -> dict[str, Any]:
    build = os.environ.get("SMT_BUILD_ID") or os.environ.get("SMTRADING_VERSION") or "dev"
    return {"build": build, "built_at": os.environ.get("SMT_BUILT_AT") or None,
            "api_started_at": _iso(API_STARTED_AT), "worker_started_at": worker_started_at}


# -- the whole view ---------------------------------------------------------------------

LABELS = {
    "services": "Servizi", "providers": "Fornitori di dati", "quotes": "Quotazioni",
    "paperclip": "Lettura di Paperclip", "cycles": "Cicli agenti di oggi",
    "watchdog": "Passaggi mancanti", "telegram": "Telegram", "costs": "Costi agenti",
    "mcp": "Errori MCP", "backup": "Backup", "price_quality": "Qualità dei prezzi",
    "quotas": "Quota delle fonti", "lab": "Laboratorio", "smmesh": "Bus della scheda (SMMesh)",
}


async def _guard(session: AsyncSession, name: str, build: Callable[[], Any]
                 ) -> dict[str, Any]:
    try:
        return await build()
    except Exception as e:  # noqa: BLE001 - one section never breaks the page
        await session.rollback()  # a failed query must not poison the next sections
        return _unreadable(LABELS[name], e)


async def _paperclip(session: AsyncSession, now: datetime, tz: str) -> tuple[dict, dict, bool]:
    cfg = await load_paperclip_config(session)
    state = await load_paperclip_state(session)
    names = {pid: a.get("name") or pid for pid, a in
             ((await model_costs.load_models(session)).get("agents") or {}).items()}
    view = cycles.today_cycles(await giri_vista.load_effective_cycles(session, now), now, tz, names)
    health = await tool_sync.load_health(session)
    tools_missing = (await load_sessions(session) or {}).get("tools_missing") or {}
    return (paperclip_reader_section(cfg.enabled, state, now,
                                     tool_sync.health_reasons(health), tools_missing),
            cycles_section(cfg.enabled, view), cfg.enabled)


async def _watchdog(session: AsyncSession, enabled: bool, today: date, start: datetime
                    ) -> dict[str, Any]:
    on = enabled and await watchdog_on(session)
    rows = (await session.execute(
        select(TelegramOutbox.created_at, TelegramOutbox.text)
        .where(TelegramOutbox.created_at >= start,
               TelegramOutbox.text.like(f"{WATCHDOG_PREFIX}%"))
        .order_by(TelegramOutbox.created_at.desc()).limit(50))).all()
    warnings = [{"at": at.isoformat(), "text": text} for at, text in rows]
    if not warnings:  # the warned items of the day (a message may have been purged)
        raw = await session.scalar(select(AppSetting.value)
                                   .where(AppSetting.key == WATCHDOG_STATE_KEY))
        if isinstance(raw, dict) and raw.get("day") == today.isoformat():
            warnings = [{"at": None, "text": f"{WATCHDOG_PREFIX}{k}"}
                        for k in raw.get("warned") or []]
    return watchdog_section(on, warnings)


async def _telegram(session: AsyncSession, now: datetime) -> dict[str, Any]:
    cfg = await load_telegram_config(session)
    pending, oldest = (await session.execute(
        select(func.count(), func.min(TelegramOutbox.created_at))
        .where(TelegramOutbox.status == OutboxStatus.pending))).one()
    failed = await session.scalar(
        select(func.count()).where(TelegramOutbox.status == OutboxStatus.failed,
                                   TelegramOutbox.created_at >= now - timedelta(hours=24)))
    return outbox_section(is_ready(cfg), cfg.paused, int(pending or 0), oldest,
                          int(failed or 0), now)


async def _costs(session: AsyncSession, today: date) -> dict[str, Any]:
    cfg = await load_paperclip_config(session)
    state = await load_paperclip_state(session)
    today_usd = Decimal(await session.scalar(
        select(func.coalesce(func.sum(AgentCostDay.api_usd + AgentCostDay.other_usd), 0))
        .where(AgentCostDay.day == today)) or 0)
    spent = sum((usd for _, _, usd in await budget.month_spend(session, today)),
                start=Decimal(0))
    month = budget.summary(today, spent, budget.resolve_budget(
        state.get("company_budget_cents"), cfg.monthly_budget_usd),
        await budget.recent_spend(session, today))
    return costs_section(today_usd, month)


async def _mcp(session: AsyncSession, now: datetime) -> dict[str, Any]:
    outcomes = list(await session.scalars(
        select(McpAuditLog.outcome).where(McpAuditLog.created_at >= now - MCP_WINDOW,
                                          ~McpAuditLog.method.like("admin:%"))))
    return mcp_section(outcomes)


async def _sentinel(session: AsyncSession, now: datetime) -> dict[str, Any]:
    try:
        on = await sentinel_settings.sentinel_on(session)
        state = await sentinel_settings.load_state(session)
    except Exception as e:  # noqa: BLE001
        await session.rollback()
        return {**_unreadable("Sentinella di sistema", e), "label": "Sentinella di sistema",
                "on": None, "open": [], "last_pass_at": None, "last_error": None,
                "alerts_7d": 0}
    return sentinel_settings.sentinel_view(on, state, now)


async def _active_auto_rules(session: AsyncSession) -> int:
    """The active automatic rules on portfolios with mode B on (they need the scalper)."""
    try:
        return await session.scalar(
            select(func.count()).select_from(AutoRule)
            .join(Portfolio, Portfolio.id == AutoRule.portfolio_id)
            .where(AutoRule.status == AUTO_RULE_ACTIVE,
                   Portfolio.auto_rules_enabled.is_(True),
                   Portfolio.status != PortfolioStatus.archived)) or 0
    except Exception:
        await session.rollback()  # the next sections read on a clean session
        raise


async def system_health(session: AsyncSession, redis, *, now: datetime | None = None
                        ) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    tz = get_settings().tz
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    start = datetime.combine(today, datetime.min.time(), tzinfo=zone)
    sections: dict[str, dict[str, Any]] = {}
    sections["services"] = await _guard(session, "services", lambda: services_section(
        redis, now.timestamp(), lambda: _active_auto_rules(session)))
    sections["providers"] = await _guard(session, "providers", lambda: providers_section(session, now))
    sections["quotes"] = await _guard(session, "quotes", lambda: quotes_section(session, redis, now))
    sections["price_quality"] = await _guard(session, "price_quality",
                                             lambda: price_quality(redis, now))
    sections["quotas"] = await _guard(session, "quotas", lambda: quotas(session, redis, now))
    enabled = False
    try:
        reader, cyc, enabled = await _paperclip(session, now, tz)
    except Exception as e:  # noqa: BLE001
        await session.rollback()
        reader = _unreadable(LABELS["paperclip"], e)
        cyc = _unreadable(LABELS["cycles"], e)
    sections["paperclip"], sections["cycles"] = reader, cyc
    sections["watchdog"] = await _guard(session, "watchdog",
                                        lambda: _watchdog(session, enabled, today, start))
    sections["telegram"] = await _guard(session, "telegram", lambda: _telegram(session, now))
    sections["costs"] = await _guard(session, "costs", lambda: _costs(session, today))
    sections["mcp"] = await _guard(session, "mcp", lambda: _mcp(session, now))
    sections["backup"] = await _guard(session, "backup", lambda: _backup(session, now))
    sections["lab"] = await _guard(session, "lab", lambda: lab_health(session, redis))
    sections["smmesh"] = await _guard(session, "smmesh", lambda: _smmesh(session))
    for key, s in sections.items():
        s["label"] = LABELS[key]
    status = worst(s["status"] for s in sections.values())
    reasons = [r for s in sections.values() if s["status"] in (WARN, BAD) for r in s["reasons"]]
    worker_started = sections["services"].get("worker_started_at")
    return {"status": status, "reasons": reasons, "checked_at": now.isoformat(),
            "sections": sections, "sentinel": await _sentinel(session, now),
            "version": version_info(worker_started)}
