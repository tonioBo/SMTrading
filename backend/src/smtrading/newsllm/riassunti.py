"""Uso 4, «Riassunti per gli agenti» (spec docs/superpowers/specs/2026-12-11-riassunti-agenti-design.md): the local
model pre-digests, per symbol held, what the Claude agents read every cycle, so they read less.

Per symbol and window (FINESTRE: `giorno` the last 24 hours, built once a day from GIORNO_DA in Rome; `intraday`
since midnight in Rome, between INTRADAY_DA and INTRADAY_A at most once every INTRADAY_OGNI and only when the inputs
changed) a digest in Redis `riassunti:<finestra>:<SIMBOLO>` (TTL):

    {simbolo, finestra, data, da, a, generato_at, modello (None: written by the code, no news), impronta,
     testo, punti: [{fatto, fonti: ["n:<news id>" | "e:<event id>"]}], tono,      ← the model's, verified
     gravi: [{id, titolo, fonte, ts, link, motivo}], conteggi {notizie, gravi, positive, negative},
     mercato {giorno, chiusura, precedente, var_1g_pct, var_5g_pct, ultimo, ultimo_at}, eventi [...],  ← the code's
     misura {caratteri_prima, caratteri_dopo, token_stimati_prima, token_stimati_dopo, risparmio_pct}}

Inputs, all already in SMTrading (no source called): the kept news of the window tagged with the symbol or tied to it
by the classification (current version) with the model's reading, the symbol's earnings and SEC filings
(`calendar_events`, 7 days back, 14 ahead), the daily bars (`bars_1d`) and the cached quote. `misura`: what the agent
would have read with get_news + get_events_history on the same items (JSON characters) against the digest; tokens
estimated as characters / 4.

The model's text is checked by `riassunti_verifica.verify` (numbers and tickers from the inputs, sources that exist);
a digest that fails is dropped together with the window's previous one (better missing than stale: the agent goes
back to get_news), and the same inputs are not asked again for SCARTO_TTL_S.

Off by default: the master switch (`local_llm` enabled) and `riassunti` (settings.SWITCH_NAMES); and the model of the
job `riassunti` is unset by default (settings.UNSET_JOBS): with no model the job does nothing and its state says so,
never another job's model. The model prepares and tells, never decides: nothing here writes orders or risk.

State (STATE_KEY): {stato: spento | senza_modello | attivo, motivo, ultimo_giro {at, fatti, scartati, codice,
errore}, oggi {giorno, fatti, scartati, codice, caratteri_prima, caratteri_dopo}, ultimi_scarti [{at, simbolo,
finestra, motivo}]}. Served digests (get_digest) are counted in Redis `riassunti:serviti:<giorno>` (count_served)."""

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.models import Decision, DecisionKind
from smtrading.agents.models import AgentPortfolio
from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.instruments.models import Instrument
from smtrading.marketdata.cache import read_quote
from smtrading.newsllm import agenti, settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.riassunti_verifica import MAX_PUNTI, MAX_TESTO, verify
from smtrading.portfolios.models import Portfolio, live_portfolio_ids
from smtrading.positions.models import Position, holds_a_lot
from smtrading.protezione import registro
from smtrading.protezione.guardia import AVVISO
from smtrading.storico.dati_models import CalendarEventRow, NewsRow
from smtrading.storico.models import Bar1d
from smtrading.valuation.service import mark_price
from smtrading.watch.models import Watchlist, WatchlistItem
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
JOB = "riassunti"
FINESTRE = ("giorno", "intraday")
PREFIX = "riassunti:"
SCARTO = "riassunti:scarto:"
SERVITI = "riassunti:serviti:"
TTL_S = {"giorno": 30 * 3600, "intraday": 12 * 3600}
SCARTO_TTL_S = 6 * 3600
SERVITI_TTL_S = 40 * 86400
STATE_KEY = "newsllm.riassunti.state"
CHECK_S = 60
GIORNO_DA = time(7, 30)
INTRADAY_DA, INTRADAY_A = time(9, 0), time(22, 0)
INTRADAY_OGNI = timedelta(hours=1)
MAX_SIMBOLI = 60
PROPOSTE_GIORNI = 3  # a proposal older than this is no longer «open»
CLOSED_OUTCOMES = frozenset({"approvata", "respinta"})
PER_GIRO = 4
MAX_NOTIZIE = 30
MAX_EVENTI = 10
EVENTI_INDIETRO, EVENTI_AVANTI = timedelta(days=7), timedelta(days=14)
MAX_SCARTI = 10
NESSUNA = "Nessuna notizia nel periodo."
SENZA_MODELLO = "nessun modello scelto per i riassunti (pagina «Elaborazioni GPU», scheda «Modelli»)"

SYSTEM = (
    "Sei l'assistente che prepara i riassunti delle notizie per gli analisti di una piattaforma di trading. "
    "Ricevi, per un titolo, il contesto di mercato, gli eventi e le notizie (ognuna con un codice come n1, e1). "
    "Rispondi SOLO con un oggetto JSON: {\"testo\": \"…\", \"punti\": [{\"fatto\": \"…\", \"fonti\": [\"n1\"]}], "
    "\"tono\": \"positivo|negativo|misto|neutro\"}. "
    f"`testo`: italiano, al massimo {MAX_TESTO} caratteri, i fatti più importanti per chi ha il titolo in portafoglio. "
    f"`punti`: al massimo {MAX_PUNTI}, un fatto ciascuno con i codici delle fonti. "
    "Regole: copia i numeri esattamente come sono negli input, non calcolarne e non inventarne; non nominare titoli o "
    "sigle che non sono negli input; non dare consigli di acquisto o vendita; se le notizie non dicono nulla di "
    "rilevante scrivilo.")


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def _ts(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _num(d: Decimal | None) -> str | None:
    if d is None:
        return None
    return format(d.normalize(), "f")


def _pct(a: Decimal, b: Decimal) -> str | None:
    if not b:
        return None
    return _num(((a / b - 1) * 100).quantize(Decimal("0.01")))


def _chars(x: Any) -> int:
    return len(json.dumps(x, ensure_ascii=False, default=str))


def _tokens(chars: int) -> int:
    return -(-chars // 4)


def rome_day(now: datetime) -> date:
    return now.astimezone(ROME).date()


def window(finestra: str, now: datetime) -> tuple[datetime, datetime]:
    if finestra == "giorno":
        return now - timedelta(hours=24), now
    midnight = datetime.combine(rome_day(now), time(0), tzinfo=ROME).astimezone(UTC)
    return midnight, now


def due_windows(now: datetime) -> list[str]:
    t = now.astimezone(ROME).time()
    out = []
    if t >= GIORNO_DA:
        out.append("giorno")
    if INTRADAY_DA <= t < INTRADAY_A:
        out.append("intraday")
    return out


# --- Redis: the digests, the drops, the served counts -----------------------------------------------------------

def _key(finestra: str, symbol: str) -> str:
    return f"{PREFIX}{finestra}:{symbol}"


async def store(redis: Any, digest: dict[str, Any]) -> None:
    await redis.set(_key(digest["finestra"], digest["simbolo"]), json.dumps(digest, ensure_ascii=False, default=str),
                    ex=TTL_S[digest["finestra"]])


async def drop(redis: Any, finestra: str, symbol: str) -> None:
    await redis.delete(_key(finestra, symbol))


async def _get(redis: Any, finestra: str, symbol: str) -> dict[str, Any] | None:
    raw = await redis.get(_key(finestra, symbol))
    if not raw:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


async def read(redis: Any, finestra: str, symbols: Iterable[str]) -> dict[str, dict[str, Any]]:
    """{symbol: digest} of the symbols that have one in `finestra`."""
    out = {}
    for sym in symbols:
        d = await _get(redis, finestra, sym)
        if d is not None:
            out[sym] = d
    return out


async def count_served(redis: Any, now: datetime, digests: list[dict[str, Any]]) -> None:
    """One get_digest answer: what the agent would have read (caratteri_prima) and what it read (caratteri_dopo)."""
    key = f"{SERVITI}{rome_day(now).isoformat()}"
    prima = sum(int((d.get("misura") or {}).get("caratteri_prima") or 0) for d in digests)
    dopo = sum(int((d.get("misura") or {}).get("caratteri_dopo") or 0) for d in digests)
    pipe = redis.pipeline()
    pipe.hincrby(key, "chiamate", 1)
    pipe.hincrby(key, "riassunti", len(digests))
    pipe.hincrby(key, "caratteri_prima", prima)
    pipe.hincrby(key, "caratteri_dopo", dopo)
    pipe.expire(key, SERVITI_TTL_S)
    await pipe.execute()


async def served(redis: Any, now: datetime, *, days: int = 7) -> list[dict[str, Any]]:
    """The served counts of the last `days` days in Rome, today first."""
    out = []
    today = rome_day(now)
    for i in range(days):
        day = (today - timedelta(days=i)).isoformat()
        raw = await redis.hgetall(f"{SERVITI}{day}") or {}
        h = {(k.decode() if isinstance(k, bytes) else k): int(v) for k, v in raw.items()}
        prima, dopo = h.get("caratteri_prima", 0), h.get("caratteri_dopo", 0)
        out.append({"giorno": day, "chiamate": h.get("chiamate", 0), "riassunti": h.get("riassunti", 0),
                    "caratteri_prima": prima, "caratteri_dopo": dopo,
                    "risparmio_pct": round((1 - dopo / prima) * 100, 1) if prima else None})
    return out


# --- state ---------------------------------------------------------------------------------------------------------

async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await settings._get(session, STATE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    await settings._put(session, STATE_KEY, state)


# --- inputs ----------------------------------------------------------------------------------------------------------

async def open_proposal_symbols(session: AsyncSession, now: datetime, portfolios: Any) -> list[str]:
    """The symbols of the open proposals of `portfolios` (a select of ids): `proposal` decisions of the last
    PROPOSTE_GIORNI days with no outcome that closes them (approvata, respinta) and no `approval` / `veto` logged
    later with the same `details.ref`; newest first."""
    since = now - timedelta(days=PROPOSTE_GIORNI)
    rows = (await session.execute(
        select(Decision.kind, Decision.symbols, Decision.details, Decision.outcome)
        .where(Decision.portfolio_id.in_(portfolios), Decision.created_at >= since,
               Decision.kind.in_((DecisionKind.proposal, DecisionKind.approval, DecisionKind.veto)))
        .order_by(Decision.id.desc()))).all()
    answered = {(d or {}).get("ref") for k, _, d, _ in rows if k != DecisionKind.proposal} - {None}
    out: list[str] = []
    for kind, symbols, details, outcome in rows:
        if kind != DecisionKind.proposal or outcome in CLOSED_OUTCOMES:
            continue
        if (details or {}).get("ref") in answered:
            continue
        out.extend(str(x).strip().upper() for x in (symbols or []) if isinstance(x, str) and x.strip())
    return out


async def universe(session: AsyncSession, *, now: datetime | None = None, agent_id: Any = None,
                   limit: int = MAX_SIMBOLI) -> list[str]:
    """The symbols worth a digest, at most `limit`, in priority order (owner decision of 11/12): held (at least a
    lot) in the portfolios not archived, then those of their open proposals, then those of the agents' watchlists.
    With `agent_id`: the same set for that agent (its portfolios, its watchlists)."""
    now = now or datetime.now(UTC)
    portfolios = live_portfolio_ids()
    if agent_id is not None:
        portfolios = portfolios.where(Portfolio.id.in_(
            select(AgentPortfolio.portfolio_id).where(AgentPortfolio.agent_id == agent_id)))
    held = list(await session.scalars(
        select(Position.symbol).where(Position.portfolio_id.in_(portfolios), holds_a_lot())
        .distinct().order_by(Position.symbol)))
    proposed = await open_proposal_symbols(session, now, portfolios)
    watch = select(WatchlistItem.symbol).join(Watchlist, Watchlist.id == WatchlistItem.watchlist_id)
    if agent_id is not None:
        watch = watch.where(Watchlist.agent_id == agent_id)
    watched = sorted({s.strip().upper() for s in await session.scalars(watch.distinct()) if s and s.strip()})
    return list(dict.fromkeys([*held, *proposed, *watched]))[:limit]


class Inputs:
    """What the model reads for one symbol and window, and what the code copies into the digest."""

    def __init__(self, symbol: str, finestra: str, since: datetime, until: datetime) -> None:
        self.symbol, self.finestra, self.since, self.until = symbol, finestra, since, until
        self.name: str | None = None
        self.news: list[tuple[NewsRow, dict | None]] = []
        self.events: list[CalendarEventRow] = []
        self.mercato: dict[str, Any] = {}
        self.refs: dict[str, str] = {}  # n1 → n:<id>, e1 → e:<id>
        self.text = ""
        self.impronta = ""

    @property
    def empty(self) -> bool:
        return not self.news and not self.events


async def _news(session: AsyncSession, symbol: str, since: datetime, until: datetime) -> list[tuple[NewsRow, dict | None]]:
    # the current readings (the latest `ok` row of each news item, whatever its version: main's ripasso of 10/12)
    tied = select(NewsClassification.news_id).where(*agenti.current(), NewsClassification.simbolo == symbol)
    rows = list(await session.scalars(
        select(NewsRow).where(NewsRow.published_at >= since, NewsRow.published_at <= until,
                              or_(NewsRow.symbols.overlap([symbol]), NewsRow.id.in_(tied)))
        .order_by(NewsRow.published_at.desc(), NewsRow.id.desc()).limit(MAX_NOTIZIE)))
    cards = await agenti.by_news_ids(session, [r.id for r in rows])
    # a text with possible hidden instructions never reaches the model that writes for the agents
    return await registro.oscura(session, [(r, cards.get(r.id)) for r in rows])


async def _events(session: AsyncSession, symbol: str, now: datetime) -> list[CalendarEventRow]:
    today = rome_day(now)
    return list(await session.scalars(
        select(CalendarEventRow).where(CalendarEventRow.symbol == symbol,
                                       CalendarEventRow.kind.in_(("earnings", "filing")),
                                       CalendarEventRow.event_date >= today - EVENTI_INDIETRO,
                                       CalendarEventRow.event_date <= today + EVENTI_AVANTI)
        .order_by(CalendarEventRow.event_date, CalendarEventRow.id).limit(MAX_EVENTI)))


async def _market(session: AsyncSession, redis: Any, symbol: str) -> dict[str, Any]:
    bars = list(await session.scalars(select(Bar1d).where(Bar1d.symbol == symbol).order_by(Bar1d.day.desc()).limit(6)))
    out: dict[str, Any] = {}
    if bars:
        out["giorno"] = bars[0].day.isoformat()
        out["chiusura"] = _num(bars[0].close)
        if len(bars) > 1:
            out["precedente"] = _num(bars[1].close)
            out["var_1g_pct"] = _pct(bars[0].close, bars[1].close)
        if len(bars) > 5:
            out["var_5g_pct"] = _pct(bars[0].close, bars[5].close)
    if redis is not None:
        try:
            q = await read_quote(redis, symbol)
        except Exception:
            q = None
            log.debug("riassunti: no quote for %s", symbol, exc_info=True)
        if q is not None:
            try:
                out["ultimo"] = _num(mark_price(q))
                out["ultimo_at"] = _iso(q.ts)
            except SMTError:
                pass
    return out


def _rome(t: datetime) -> str:
    return t.astimezone(ROME).strftime("%Y-%m-%d %H:%M")


def render(inp: Inputs) -> str:
    """The text the model reads (and the verification checks against)."""
    lines = [f"SIMBOLO: {inp.symbol}" + (f" ({inp.name})" if inp.name else ""),
             f"PERIODO: {_rome(inp.since)} - {_rome(inp.until)} (ora di Roma)"]
    m = inp.mercato
    if m:
        parts = []
        if m.get("chiusura"):
            parts.append(f"chiusura {m['giorno']} {m['chiusura']}")
        if m.get("precedente"):
            parts.append(f"precedente {m['precedente']}")
        if m.get("var_1g_pct"):
            parts.append(f"variazione 1 giorno {m['var_1g_pct']}%")
        if m.get("var_5g_pct"):
            parts.append(f"variazione 5 giorni {m['var_5g_pct']}%")
        if m.get("ultimo"):
            parts.append(f"ultimo prezzo {m['ultimo']}")
        lines.append("MERCATO: " + "; ".join(parts))
    if inp.events:
        lines.append(f"EVENTI ({len(inp.events)}):")
        for i, e in enumerate(inp.events, 1):
            extra = " ".join(x for x in (e.form and f"modulo {e.form}", e.forecast and f"stima {e.forecast}",
                                         e.actual and f"effettivo {e.actual}") if x)
            lines.append(f"[e{i}] {e.event_date.isoformat()} {e.kind}: {e.title}" + (f" ({extra})" if extra else ""))
    lines.append(f"NOTIZIE ({len(inp.news)}):")
    for i, (n, card) in enumerate(inp.news, 1):
        c = card or {}
        tags = " ".join(x for x in (c.get("tipo") and f"tipo={c['tipo']}", c.get("direzione") and
                                    f"direzione={c['direzione']}", card is not None and
                                    f"grave={'sì' if c.get('grave') else 'no'}",
                                    c.get("motivo") and f"motivo={c['motivo']}") if x)
        lines.append(f"[n{i}] {_rome(n.published_at)} · {n.source or n.provider} · {n.title}" +
                     (f" · {tags}" if tags else ""))
    return "\n".join(lines)


async def gather(session: AsyncSession, redis: Any, symbol: str, finestra: str, now: datetime) -> Inputs:
    since, until = window(finestra, now)
    inp = Inputs(symbol, finestra, since, until)
    inp.name = await session.scalar(select(Instrument.name).where(Instrument.symbol == symbol))
    inp.news = await _news(session, symbol, since, until)
    inp.events = await _events(session, symbol, now)
    inp.mercato = await _market(session, redis, symbol)
    inp.refs = {**{f"n{i}": f"n:{n.id}" for i, (n, _) in enumerate(inp.news, 1)},
                **{f"e{i}": f"e:{e.id}" for i, e in enumerate(inp.events, 1)}}
    inp.text = render(inp)
    finger = {"f": finestra, "n": [(n.id, (c or {}).get("classificata_at")) for n, c in inp.news],
              "e": [(e.id, _iso(e.updated_at)) for e in inp.events],
              "b": [inp.mercato.get("giorno"), inp.mercato.get("chiusura")]}
    if hidden := [n.id for n, _ in inp.news if n.title == AVVISO]:  # withheld since: the digest is made again
        finger["x"] = hidden
    inp.impronta = hashlib.sha256(json.dumps(finger, default=str).encode()).hexdigest()[:24]
    return inp


def raw_view(inp: Inputs) -> list[dict[str, Any]]:
    """What the agent reads today for the same items: get_news's items and get_events_history's events."""
    news = [{"id": f"smt:{n.id}", "ts": _iso(n.published_at), "headline": n.title, "summary": None, "url": n.link,
             "source": n.source or n.provider, "symbols": list(n.symbols or []),
             **({agenti.FIELD: c} if c else {})} for n, c in inp.news]
    events = [{"kind": e.kind, "symbol": e.symbol, "title": e.title, "date": e.event_date.isoformat(),
               "time": _iso(e.event_time), "form": e.form, "forecast": e.forecast, "actual": e.actual,
               "link": e.link, "source": e.source} for e in inp.events]
    return [*news, *events]


def request_body(model: str, inp: Inputs) -> dict[str, Any]:
    return {"model": model, "temperature": 0, "max_tokens": 700,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": inp.text}]}


def _map_refs(text: str, refs: dict[str, str]) -> str:
    return re.sub(r"(?<![\w])([ne]\d+)(?![\w])", lambda m: refs.get(m.group(1), m.group(1)), text)


def build_digest(inp: Inputs, cleaned: dict[str, Any] | None, model: str | None, now: datetime) -> dict[str, Any]:
    """The digest: the model's verified part (or the code's «no news») and the code's parts, with its size."""
    gravi = [{"id": n.id, "titolo": n.title, "fonte": n.source or n.provider, "ts": _iso(n.published_at),
              "link": n.link, "motivo": (c or {}).get("motivo")} for n, c in inp.news if (c or {}).get("grave")]
    dirs = [(c or {}).get("direzione") for _, c in inp.news]
    d: dict[str, Any] = {
        "simbolo": inp.symbol, "finestra": inp.finestra, "data": rome_day(now).isoformat(),
        "da": _iso(inp.since), "a": _iso(inp.until), "generato_at": _iso(now), "modello": model,
        "impronta": inp.impronta}
    if cleaned is None:
        d.update({"testo": NESSUNA, "punti": [], "tono": "neutro"})
    else:
        d.update({"testo": _map_refs(cleaned["testo"], inp.refs),
                  "punti": [{"fatto": _map_refs(p["fatto"], inp.refs), "fonti": [inp.refs[f] for f in p["fonti"]]}
                            for p in cleaned["punti"]],
                  "tono": cleaned["tono"]})
    d.update({
        "gravi": gravi,
        "conteggi": {"notizie": len(inp.news), "gravi": len(gravi), "positive": dirs.count("positiva"),
                     "negative": dirs.count("negativa")},
        "mercato": inp.mercato,
        "eventi": [{"id": e.id, "tipo": e.kind, "data": e.event_date.isoformat(), "titolo": e.title, "modulo": e.form,
                    "link": e.link} for e in inp.events],
    })
    prima, dopo = _chars(raw_view(inp)), _chars(d)
    d["misura"] = {"caratteri_prima": prima, "caratteri_dopo": dopo, "token_stimati_prima": _tokens(prima),
                   "token_stimati_dopo": _tokens(dopo),
                   "risparmio_pct": round((1 - dopo / prima) * 100, 1) if prima else None}
    return d


# --- the worker job --------------------------------------------------------------------------------------------------

class RiassuntiJob:
    """The worker job «riassunti modello locale» (behind the startup gate): a pass every CHECK_S."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._check_s = check_s

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("riassunti: tick failed", exc_info=True)
            await job_tick()
            await asyncio.sleep(self._check_s)

    async def _set_state(self, state: dict[str, Any], **changes: Any) -> None:
        if all(state.get(k) == v for k, v in changes.items()):
            return
        state.update(changes)
        async with self._sm() as s:
            await save_state(s, state)
            await s.commit()

    async def _todo(self, now: datetime) -> list[tuple[str, str]]:
        """(symbol, window) pairs worth a look now, cheapest checks first (no input read)."""
        wins = due_windows(now)
        if not wins:
            return []
        async with self._sm() as s:
            syms = await universe(s, now=now)
        today = rome_day(now).isoformat()
        out = []
        for sym in syms:
            for fin in wins:
                cur = await _get(self._redis, fin, sym)
                if cur is None or fin == "giorno" and cur.get("data") != today:
                    out.append((sym, fin))
                elif fin == "intraday":
                    at = _ts(cur.get("generato_at"))
                    if cur.get("data") != today or at is None or now - at >= INTRADAY_OGNI:
                        out.append((sym, fin))
        return out

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            sw = await settings.load_switches(s)
            model = await settings.job_model(s, JOB)
            state = await load_state(s)
        if not (sw[settings.MASTER] and sw[JOB]):
            await self._set_state(state, stato="spento", motivo="interruttore spento" if sw[settings.MASTER]
                                  else "modello locale spento")
            return None
        if model is None:
            await self._set_state(state, stato="senza_modello", motivo=SENZA_MODELLO)
            return None
        state.update(stato="attivo", motivo=None, modello=model)
        day = rome_day(now).isoformat()
        oggi = state.get("oggi") if isinstance(state.get("oggi"), dict) and state["oggi"].get("giorno") == day else {
            "giorno": day, "fatti": 0, "scartati": 0, "codice": 0, "caratteri_prima": 0, "caratteri_dopo": 0}
        giro = {"at": _iso(now), "fatti": 0, "scartati": 0, "codice": 0, "errore": None}
        work: list[Inputs] = []
        for sym, fin in await self._todo(now):
            if len(work) >= PER_GIRO:
                break
            async with self._sm() as s:
                inp = await gather(s, self._redis, sym, fin, now)
            cur = await _get(self._redis, fin, sym)
            if cur is not None and cur.get("impronta") == inp.impronta and cur.get("data") == day:
                continue  # intraday, nothing new since the last one
            scarto = await self._redis.get(f"{SCARTO}{fin}:{sym}")
            if scarto is not None and (scarto.decode() if isinstance(scarto, bytes) else scarto) == inp.impronta:
                continue  # these very inputs were dropped: not asked again
            work.append(inp)
        llm = [i for i in work if not i.empty]
        for inp in (i for i in work if i.empty):  # no news nor events: the code's digest, no model
            d = build_digest(inp, None, None, now)
            await store(self._redis, d)
            self._count(oggi, giro, d, "codice")
        if llm:
            await self._ask(llm, model, now, state, oggi, giro)
        state["oggi"] = oggi
        state["ultimo_giro"] = giro if work else state.get("ultimo_giro")
        async with self._sm() as s:
            await save_state(s, state)
            await s.commit()
        return giro

    @staticmethod
    def _count(oggi: dict, giro: dict, d: dict, kind: str) -> None:
        oggi[kind] = oggi.get(kind, 0) + 1
        giro[kind] = giro.get(kind, 0) + 1
        oggi["caratteri_prima"] = oggi.get("caratteri_prima", 0) + d["misura"]["caratteri_prima"]
        oggi["caratteri_dopo"] = oggi.get("caratteri_dopo", 0) + d["misura"]["caratteri_dopo"]

    async def _ask(self, work: list[Inputs], model: str, now: datetime, state: dict, oggi: dict, giro: dict) -> None:
        async with self._sm() as s:
            try:
                prep = await settings.prepare(s, JOB)
            except SMTError as e:
                giro["errore"] = str(e.message)[:300]
                return
        try:
            async with gateway.use_source(prep, self._sm, self._redis) as src:
                for inp in work:
                    try:
                        answer, _ = await src.chat(request_body(model, inp))  # type: ignore[attr-defined]
                        cleaned, why = verify(answer, inp.text, set(inp.refs))
                    except LlmRejected as e:
                        cleaned, why = None, f"richiesta rifiutata ({e})"
                    if cleaned is None:
                        await self._drop(inp, why or "?", now, state, oggi, giro)
                    else:
                        d = build_digest(inp, cleaned, model, now)
                        await store(self._redis, d)
                        self._count(oggi, giro, d, "fatti")
                    await job_tick()
        except (LlmUnavailable, SMTError) as e:
            giro["errore"] = str(getattr(e, "message", None) or e)[:300]
            log.info("riassunti: %s; the rest at the next pass", giro["errore"])

    async def _drop(self, inp: Inputs, why: str, now: datetime, state: dict, oggi: dict, giro: dict) -> None:
        await drop(self._redis, inp.finestra, inp.symbol)
        await self._redis.set(f"{SCARTO}{inp.finestra}:{inp.symbol}", inp.impronta, ex=SCARTO_TTL_S)
        oggi["scartati"] = oggi.get("scartati", 0) + 1
        giro["scartati"] = giro.get("scartati", 0) + 1
        prev = state.get("ultimi_scarti") if isinstance(state.get("ultimi_scarti"), list) else []
        state["ultimi_scarti"] = [{"at": _iso(now), "simbolo": inp.symbol, "finestra": inp.finestra,
                                   "motivo": why[:200]}, *prev][:MAX_SCARTI]
        log.info("riassunti: %s %s dropped: %s", inp.symbol, inp.finestra, why)


__all__ = ["FINESTRE", "RiassuntiJob", "build_digest", "count_served", "drop", "gather", "load_state", "read",
           "render", "served", "store", "universe", "window"]
