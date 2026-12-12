"""The worker job «umore social» (behind the startup gate; spec 2026-12-11-umore-social-design.md). Every CHECK_S:

1. stops, saying why in the state (`fermo`), when: the switch `umore` is off («spento»), the local model's master
   switch is off («modello locale spento»), no model is chosen for the job `umore` («nessun modello scelto»: never
   another job's model), no social source is on («nessuna fonte accesa»);
2. a round every ROUND_S: the titles that matter (`servizio.symbols_that_matter`, the real-money holdings first),
   for each source on at most REQUESTS_PER_ROUND searches (the other titles rotate from round to round:
   `servizio.rotate`), at most `fonti.MAX_LIMIT` recent posts per search term; a post is stored once per symbol
   (fingerprint), only its excerpt and time (`testo`), never older than MAX_POST_AGE. A source that fails (down,
   credentials refused, its rate limit) stops for this round, the others go on;
3. the local model reads the posts not read yet (at most SCORE_MAX per tick, newest first; stops at the first
   failure to reach it, the rest at the next tick): tono, argomento, voce, spam (`prompt`);
4. `umore_avviso` on: a title held on a real-money portfolio with `picco_menzioni` or `tono_crollato` today gets one
   Telegram message a day (category `event`, informative: never an order);
5. once a day the posts older than KEEP_DAYS are deleted.

State (app_settings STATE_KEY): `fermo`, `last_round_at`, `rotazione`, `ultimo_giro` {at, raccolti, letti, errori_fonti},
`ultima_lettura` {at, letti, errori}, `ultimo_errore`, `avvisi` {giorno, simboli}, `pulizia` (the day), `prima_ricerca`
{symbol: the Rome day of its first search that a source answered, never moved}: the baseline of the signals counts
from there (`servizio.observed_since`, `aggregate.MIN_BASELINE_DAYS`). Nothing raises out of `run`."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.datasources.base import NotConfigured, SourceError
from smtrading.instruments.models import Instrument
from smtrading.newsllm import adesso, settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.risk.models import AppSetting
from smtrading.telegram.outbox import enqueue
from smtrading.umore import prompt, servizio, testo
from smtrading.umore.fonti import MAX_LIMIT
from smtrading.umore.models import SocialPost
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CHECK_S = 60
ROUND_S = 60 * 60
SCORE_MAX = 120
REQUESTS_PER_ROUND = 25  # searches per source and round, under the connectors' 30 a minute
MAX_POST_AGE = timedelta(days=7)
KEEP_DAYS = 90
STATE_KEY = servizio.STATE_KEY
JOB = "umore"  # the switch, the job of `newsllm.settings.JOBS`, the panel «Adesso»
ALERT_SWITCH = "umore_avviso"
ALERT_SIGNALS = ("picco_menzioni", "tono_crollato")
TG_SOURCE = "system:gpu"
LABELS = {"picco_menzioni": "picco di menzioni", "tono_crollato": "tono crollato"}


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


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await session.scalar(select(AppSetting.value).where(AppSetting.key == STATE_KEY))
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    stmt = insert(AppSetting).values(key=STATE_KEY, value=state)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": state}))


def _num(v: str | None) -> str:
    return "n.d." if v is None else v.replace(".", ",")


def _base(day: dict[str, Any]) -> str:
    """The baseline, or «storico insufficiente» when the title has not been observed long enough (never a 0)."""
    if not day.get("storico_sufficiente") or day.get("media_30g") is None:
        return "storico insufficiente per una media"
    return f"media 30 giorni {_num(day['media_30g'])}"


def render_alert(symbol: str, day: dict[str, Any], signals: list[str]) -> str:
    lines = [f"📣 UMORE SOCIAL · {symbol} (in posizione su un conto reale)",
             (f"Oggi: {', '.join(LABELS[s] for s in signals)} — {day['menzioni']} menzioni "
              f"({_base(day)}), tono medio {_num(day['tono_medio'])}")]
    if day["voci"]:
        lines.append(f"Voci non confermate: {day['voci']}")
    lines.append("Da post pubblici letti dal modello locale: contesto da verificare, non un ordine.")
    return "\n".join(lines)


class UmoreJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._check_s = check_s

    async def run(self) -> None:
        while True:
            await self.safe_tick()
            await job_tick()
            await asyncio.sleep(self._check_s)

    async def safe_tick(self) -> dict[str, Any] | None:
        try:
            return await self.tick()
        except Exception:
            log.warning("umore social: tick failed", exc_info=True)
            return None

    async def _why_stopped(self) -> tuple[str | None, list[str], dict[str, bool]]:
        async with self._sm() as s:
            sw = await settings.load_switches(s)
            if not sw[JOB]:
                return "spento", [], sw
            if not sw[settings.MASTER]:
                return "modello locale spento", [], sw
            if await settings.job_model(s, JOB) is None:
                return "nessun modello scelto", [], sw
            sources = await servizio.sources_on(s)
        return (None if sources else "nessuna fonte accesa"), sources, sw

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            state = await load_state(s)
        why, sources, sw = await self._why_stopped()
        if why is not None:
            if state.get("fermo") != why:
                state["fermo"] = why
                await self._save(state)
            return None
        state["fermo"] = None
        out = {"raccolti": 0, "letti": 0}
        last = _ts(state.get("last_round_at"))
        if last is None or now - last >= timedelta(seconds=ROUND_S):
            raccolti, errori, fatti, cercati = await self._collect(sources, now, int(state.get("rotazione") or 0))
            state["rotazione"] = int(state.get("rotazione") or 0) + fatti
            first = state.get("prima_ricerca") if isinstance(state.get("prima_ricerca"), dict) else {}
            day = servizio.day_of(now).isoformat()
            state["prima_ricerca"] = {**{sym: day for sym in sorted(cercati)}, **first}
            out["raccolti"] = raccolti
            state["last_round_at"] = _iso(now)
            state["ultimo_giro"] = {"at": _iso(now), "raccolti": raccolti, "errori_fonti": errori}
        letti, errori_lettura, errore = await self._score(now)
        out["letti"] = letti
        if "ultimo_giro" in state and state["ultimo_giro"].get("at") == _iso(now):
            state["ultimo_giro"]["letti"] = letti
        if letti or errori_lettura or errore:
            state["ultima_lettura"] = {"at": _iso(now), "letti": letti, "errori": errori_lettura}
        state["ultimo_errore"] = errore
        if sw[ALERT_SWITCH]:
            await self._alerts(state, now)
        today = servizio.day_of(now).isoformat()
        if state.get("pulizia") != today:
            async with self._sm() as s:
                await s.execute(delete(SocialPost).where(SocialPost.postato_at < now - timedelta(days=KEEP_DAYS)))
                await s.commit()
            state["pulizia"] = today
        await self._save(state)
        return out

    async def _save(self, state: dict[str, Any]) -> None:
        async with self._sm() as s:
            await save_state(s, state)
            await s.commit()

    async def _collect(self, sources: list[str], now: datetime,
                       offset: int) -> tuple[int, dict[str, str], int, set[str]]:
        """(posts stored, errors per source, titles outside the real holdings searched: the next offset's step, the
        titles a source answered for, posts or not)."""
        async with self._sm() as s:
            held = await servizio.real_held(s)
            symbols = servizio.rotate(await servizio.symbols_that_matter(s), held, offset)
            names = dict((await s.execute(select(Instrument.symbol, Instrument.name)
                                          .where(Instrument.symbol.in_(symbols)))).all()) if symbols else {}
            preps = {}
            for name in sources:
                try:
                    preps[name] = await gateway.prepare_source(s, name)
                except SMTError:
                    continue
        plan: list[tuple[str, str]] = []  # (symbol, term) within the round's budget
        for sym in symbols:
            terms = testo.search_terms(sym, names.get(sym))
            if len(plan) + len(terms) > REQUESTS_PER_ROUND:
                break
            plan += [(sym, t) for t in terms]
        step = len({sym for sym, _ in plan} - held)
        stored, errors, searched = 0, {}, set()
        for name, prep in preps.items():
            async with gateway.use_source(prep, self._sm, self._redis) as src:
                try:
                    for sym, term in plan:
                        posts = await src.cerca(term, MAX_LIMIT)  # type: ignore[attr-defined]
                        stored += await self._store(name, sym, posts, now)
                        searched.add(sym)
                        await job_tick()
                except (SourceError, NotConfigured, SMTError) as e:
                    errors[name] = str(getattr(e, "message", None) or e)[:300]
                    log.info("umore social: %s stopped for this round: %s", name, errors[name])
        return stored, errors, step, searched

    async def _store(self, source: str, symbol: str, posts: list, now: datetime) -> int:
        values = []
        for p in posts:
            ex = testo.excerpt(p.testo)
            if ex and p.postato_at >= now - MAX_POST_AGE:
                values.append({"fonte": source, "simbolo": symbol, "impronta": testo.fingerprint(source, p.id),
                               "estratto": ex, "postato_at": p.postato_at, "letto_at": now})
        if not values:
            return 0
        async with self._sm() as s:
            ids = (await s.scalars(insert(SocialPost).values(values)
                                   .on_conflict_do_nothing(constraint="uq_social_posts_fonte_impronta_simbolo")
                                   .returning(SocialPost.id))).all()
            await s.commit()
        return len(ids)

    async def _score(self, now: datetime) -> tuple[int, int, str | None]:
        async with self._sm() as s:
            pending = list((await s.scalars(select(SocialPost).where(SocialPost.esito.is_(None))
                                            .order_by(SocialPost.postato_at.desc(), SocialPost.id.desc())
                                            .limit(SCORE_MAX))).all())
            if not pending:
                return 0, 0, None
            try:
                prep = await settings.prepare(s, JOB)
            except (SMTError, ValueError) as e:
                return 0, 0, str(getattr(e, "message", None) or e)[:300]
        ok = bad = 0
        error = None
        await adesso.inizia(self._redis, JOB, totale=len(pending))
        try:
            async with gateway.use_source(prep, self._sm, self._redis) as src:
                for p in pending:
                    try:
                        values = await self._read_one(src, p)
                    except (LlmUnavailable, SMTError) as e:
                        error = str(getattr(e, "message", None) or e)[:300]
                        log.info("umore social: %s; %d posts left for the next tick", error,
                                 len(pending) - ok - bad)
                        break
                    if values["esito"] == "ok":
                        ok += 1
                    else:
                        bad += 1
                    async with self._sm() as s:
                        await s.execute(SocialPost.__table__.update().where(SocialPost.id == p.id)
                                        .values(**values, valutato_at=now))
                        await s.commit()
                    await adesso.avanza(self._redis, JOB, fatti=ok + bad)
                    await job_tick()
        except SMTError as e:  # never expected: the failures are caught above
            error = str(e.message)[:300]
        finally:
            await adesso.finisci(self._redis, JOB)
        return ok, bad, error

    @staticmethod
    async def _read_one(src: Any, p: SocialPost) -> dict[str, Any]:
        base: dict[str, Any] = {"modello": src.model, "versione": prompt.PROMPT_VERSION}
        try:
            text, secs = await src.chat(prompt.request_body(src.model, p.simbolo, p.estratto))
        except LlmRejected as e:
            if await src.serves_model() is not True:
                raise src._fail(f"{e}: modello «{src.model}» non configurato in llama-swap") from None
            return {**base, "esito": "errore", "errore": f"richiesta rifiutata dal modello ({e})"}
        base["seconds"] = Decimal(str(round(secs, 2)))
        try:
            r = prompt.parse_answer(text)
        except ValueError as e:
            return {**base, "esito": "errore", "errore": f"risposta non valida: {e}"[:300]}
        return {**base, "esito": "ok", "tono": r.tono, "argomento": r.argomento, "voce": r.voce, "spam": r.spam}

    async def _alerts(self, state: dict[str, Any], now: datetime) -> None:
        today = servizio.day_of(now)
        prev = state.get("avvisi") if isinstance(state.get("avvisi"), dict) else {}
        told = set(prev.get("simboli") or []) if prev.get("giorno") == today.isoformat() else set()
        async with self._sm() as s:
            for sym in sorted(await servizio.real_held(s) - told):
                (day,) = await servizio.giorni(s, sym, today, today)
                signals = [x for x in ALERT_SIGNALS if x in day["segnali"]]
                if not signals:
                    continue
                await enqueue(s, source=TG_SOURCE, category="event", level="info",
                              text=render_alert(sym, day, signals))
                told.add(sym)
            await s.commit()
        state["avvisi"] = {"giorno": today.isoformat(), "simboli": sorted(told)}
