"""The worker job «informazioni» (behind the startup gate): the five pieces of information for the agents of 16/12.

Every CHECK_S, only between ORA_DA and ORA_A (Rome: the card's nights are for the model tests and the news'
backfill), each part when its switch is on (all OFF by default), its cadence (`OGNI_S`) has passed and — for the
parts that ask the model — the master switch is on and a model is chosen for its job (none by default: «nessun
modello scelto», never another job's model):

- `voci` (uso 9): the news classified since the last pass (published in the last VOCI_GIORNI) that look like a
  rumour (`voci.sospetta`), at most VOCI_PER_PASSAGGIO, read by the model; a row each (`info_voci`).
- `dati_macro` (uso 6): the economic calendar's high-importance USD/EUR releases of the last hours
  (`macro.da_leggere`): the news after the release matching the event, read by the model when they changed since
  the last try; the value checked in their text and compared with the consensus by code (`info_macro`).
- `banche_centrali` (uso 5): the Fed's and the ECB's feeds (`banche.FEEDS`, robots.txt respected, RITMO_S between
  requests), new documents stored; at most BANCHE_PER_PASSAGGIO pages read by the model with the bank's previous
  document in front (`info_banche`).
- `internal_dealing` (uso 7): the Form 4 of the US titles that matter (`umore.servizio.symbols_that_matter`) filed
  in the last INSIDER_GIORNI, read by code (`insider.parse_form4`, `info_insider`); no model, no master needed.
- `legami` (uso 8): for one held US title per pass whose latest annual report (10-K, 20-F) was not read yet, its
  passages about customers, suppliers and competition read by the model (`info_legami`, `info_legami_letture`).

The model not answering (or the card busy: GpuOccupata) ends that part's pass: the rest at the next one. Nothing here
writes orders, risk or messages: only its tables and its state (STATE_KEY: {parte: {at, esito, …}}).
Nothing raises out of `run`."""

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common import robots
from smtrading.common.errors import SMTError
from smtrading.datasources import gateway, sec_edgar
from smtrading.datasources.base import SourceError
from smtrading.documenti.testo import html_to_text
from smtrading.informazioni import banche, insider, legami, macro, servizio, voci
from smtrading.informazioni.models import (
    EsitoMacro,
    Legame,
    LetturaLegami,
    NotaBanca,
    OperazioneInsider,
    VoceNotizia,
)
from smtrading.newsllm import settings
from smtrading.newsllm.agenti import current
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.newsllm.models import NewsClassification, NewsText
from smtrading.risk.models import AppSetting
from smtrading.storico.dati_models import NewsRow
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
STATE_KEY = "informazioni.state"
CHECK_S = 60
ORA_DA, ORA_A = time(7, 0), time(21, 0)
PARTI = ("voci", "dati_macro", "banche_centrali", "internal_dealing", "legami")
SENZA_MODELLO = frozenset({"internal_dealing"})
OGNI_S = {"voci": 60, "dati_macro": 300, "banche_centrali": 900, "internal_dealing": 1800, "legami": 3600}
VOCI_GIORNI = 3
VOCI_SCANSIONE = 500
VOCI_PER_PASSAGGIO = 20
BANCHE_GIORNI = 3
BANCHE_PER_PASSAGGIO = 3
BANCHE_TENTATIVI = 3
RITMO_S = 5.0  # between two requests to the banks' sites (the ECB's Crawl-delay)
USER_AGENT = sec_edgar.USER_AGENT
HTTP_TIMEOUT_S = 20.0
MAX_PAGINA = 3_000_000
INSIDER_GIORNI = 90
INSIDER_PER_PASSAGGIO = 30
LEGAMI_FORMS = ("10-K", "20-F")
LETTURA_TIMEOUT_S = 180.0
NO_MODEL = "nessun modello scelto"
# a rumour or an annual report whose answer was not valid is read once more a day later, then left
TENTATIVI = 2
RIPROVA_DOPO = timedelta(days=1)
FERMI = ("spento", "modello locale spento", NO_MODEL)  # a part switched on again runs at once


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


def _msg(e: BaseException) -> str:
    return str(getattr(e, "message", None) or e)[:300]


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await session.scalar(select(AppSetting.value).where(AppSetting.key == STATE_KEY))
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    stmt = insert(AppSetting).values(key=STATE_KEY, value=state)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": state}))


def in_orario(now: datetime) -> bool:
    t = now.astimezone(ROME).time()
    return ORA_DA <= t < ORA_A


class Fermo(Exception):
    """A part ends its pass (the model does not answer, the card is busy, a source is off): plain Italian."""


class InformazioniJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S,
                 ritmo_s: float = RITMO_S) -> None:
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._check_s = check_s
        self._ritmo_s = ritmo_s

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("informazioni: tick failed", exc_info=True)
            await job_tick()
            await asyncio.sleep(self._check_s)

    async def _save(self, state: dict[str, Any]) -> None:
        async with self._sm() as s:
            await save_state(s, state)
            await s.commit()

    async def tick(self, *, solo: tuple[str, ...] = PARTI) -> dict[str, Any]:
        """One pass; returns {parte: its outcome} for the parts that ran or stopped."""
        now = self._clock()
        async with self._sm() as s:
            state = await load_state(s)
            sw = await settings.load_switches(s)
            models = await settings.load_models(s)
        out: dict[str, Any] = {}
        if not in_orario(now):
            return out
        for parte in solo:
            prev = state.get(parte) if isinstance(state.get(parte), dict) else {}
            why = self._why_stopped(parte, sw, models)
            if why is not None:
                if prev.get("esito") != why:
                    state[parte] = {**prev, "esito": why}
                    await self._save(state)
                out[parte] = why
                continue
            last = _ts(prev.get("at"))
            if (last is not None and now - last < timedelta(seconds=OGNI_S[parte])
                    and prev.get("esito") not in FERMI):
                continue
            try:
                res = await getattr(self, f"_{parte}")(now, state)
                res = {"esito": "ok", **res}
            except Fermo as e:
                res = {"esito": str(e)[:300]}
            except SMTError as e:  # a source off or over its limit (`gateway.use_source`)
                res = {"esito": _msg(e)}
            except Exception as e:
                log.warning("informazioni: %s failed", parte, exc_info=True)
                res = {"esito": f"errore: {type(e).__name__}"}
            after = state.get(parte) if isinstance(state.get(parte), dict) else {}
            state[parte] = {**{k: v for k, v in after.items() if k.startswith("_")}, "at": _iso(now), **res}
            await self._save(state)
            out[parte] = res
            await job_tick()
        return out

    @staticmethod
    def _why_stopped(parte: str, sw: dict[str, bool], models: dict[str, str | None]) -> str | None:
        if not sw.get(parte):
            return "spento"
        if parte in SENZA_MODELLO:
            return None
        if not sw[settings.MASTER]:
            return "modello locale spento"
        if models.get(parte) is None:
            return NO_MODEL
        return None

    # --- the model ---------------------------------------------------------------------------------------------------
    async def _prep(self, lavoro: str, timeout_s: float | None = None) -> gateway.Prepared:
        async with self._sm() as s:
            try:
                prep = await settings.prepare(s, lavoro)
            except SMTError as e:
                raise Fermo(_msg(e)) from None
        if timeout_s:
            prep = dataclasses.replace(prep, config={**prep.config, "timeout_s": max(
                float(prep.config.get("timeout_s") or 0), timeout_s)})
        return prep

    @staticmethod
    async def _ask(llm: Any, body: dict[str, Any]) -> tuple[str | None, float, str | None]:
        """(answer, seconds, refusal): LlmUnavailable leaves as Fermo; a request the model refuses is (None, 0, why)."""
        try:
            text, secs = await llm.chat(body)
        except LlmRejected as e:
            if await llm.serves_model() is not True:
                raise Fermo(f"{e}: modello «{llm.model}» non configurato in llama-swap") from None
            return None, 0.0, f"richiesta rifiutata dal modello ({e})"[:300]
        except LlmUnavailable as e:
            raise Fermo(_msg(e)) from None
        await job_tick()
        return text, secs, None

    # --- voci --------------------------------------------------------------------------------------------------------
    async def _voci(self, now: datetime, state: dict[str, Any]) -> dict[str, Any]:
        mark = state.get("voci") if isinstance(state.get("voci"), dict) else {}
        at, cid = _ts(mark.get("_dal")), mark.get("_id")
        since = now - timedelta(days=VOCI_GIORNI)
        async with self._sm() as s:
            q = (select(NewsClassification.id, NewsClassification.classified_at, NewsRow.id, NewsRow.title,
                        NewsText.testo)
                 .join(NewsRow, NewsRow.id == NewsClassification.news_id)
                 .outerjoin(NewsText, NewsText.news_id == NewsRow.id)
                 .where(*current(), NewsRow.published_at >= since)
                 .order_by(NewsClassification.classified_at, NewsClassification.id).limit(VOCI_SCANSIONE))
            if at is not None and isinstance(cid, int):
                q = q.where(tuple_(NewsClassification.classified_at, NewsClassification.id) > (at, cid))
            rows = (await s.execute(q)).all()
            done = set(await s.scalars(select(VoceNotizia.news_id).where(
                VoceNotizia.news_id.in_([r[2] for r in rows])))) if rows else set()
            # an invalid answer of a day ago, tried once more (never a loop: TENTATIVI reads at most)
            retry = (await s.execute(
                select(VoceNotizia.news_id, NewsRow.title, NewsText.testo, VoceNotizia.tentativi)
                .join(NewsRow, NewsRow.id == VoceNotizia.news_id)
                .outerjoin(NewsText, NewsText.news_id == NewsRow.id)
                .where(VoceNotizia.esito == "errore", VoceNotizia.tentativi < TENTATIVI,
                       VoceNotizia.letto_at <= now - RIPROVA_DOPO, NewsRow.published_at >= since)
                .order_by(VoceNotizia.letto_at).limit(VOCI_PER_PASSAGGIO))).all()
        letti = errori = sospette = riprovate = 0
        stop: str | None = None
        last: tuple[datetime, int] | None = None
        held: list[Any] = []  # [the source's context, the source] once the model is needed
        # the rumour filter (regular expressions over up to VOCI_SCANSIONE texts) in a thread: the worker's loop also
        # serves the synthetic stops of real positions
        cand = await asyncio.to_thread(_sospette, [(r[2], r[3], r[4]) for r in rows], done)

        async def leggi(news_id: int, title: str, testo: str | None, tentativi: int) -> bool:
            """One reading stored (True: a valid answer); Fermo when the model does not answer."""
            if not held:
                prep = await self._prep("voci")
                cm = gateway.use_source(prep, self._sm, self._redis)
                held.extend([cm, await cm.__aenter__()])
            llm = held[1]
            text, secs, refused = await self._ask(llm, voci.request_body(llm.model, title, testo))
            values: dict[str, Any] = {"news_id": news_id, "modello": llm.model, "versione": voci.PROMPT_VERSION,
                                      "letto_at": now, "seconds": Decimal(str(round(secs, 2))),
                                      "tentativi": tentativi, "non_confermata": None, "motivo": None, "errore": None}
            try:
                if refused:
                    raise ValueError(refused)
                flag, motivo = voci.parse_answer(text or "")
                values.update(esito="ok", non_confermata=flag, motivo=motivo)
            except ValueError as e:
                values.update(esito="errore", errore=f"risposta non valida: {e}"[:300])
            async with self._sm() as s:
                await s.execute(insert(VoceNotizia).values(**values).on_conflict_do_update(
                    index_elements=["news_id"], set_={k: v for k, v in values.items() if k != "news_id"}))
                await s.commit()
            return values["esito"] == "ok"

        try:
            for news_id, title, testo, tentativi in retry:
                try:
                    ok = await leggi(news_id, title, testo, tentativi + 1)
                except Fermo as e:
                    stop = str(e)
                    break
                riprovate += 1
                letti, errori = letti + ok, errori + (not ok)
            for c_id, c_at, news_id, title, testo in ([] if stop else rows):
                if news_id in cand:
                    sospette += 1
                    if letti + errori >= VOCI_PER_PASSAGGIO:
                        break
                    try:
                        ok = await leggi(news_id, title, testo, 1)
                    except Fermo as e:
                        stop = str(e)
                        break
                    letti, errori = letti + ok, errori + (not ok)
                last = (c_at, c_id)
        finally:
            if held:
                await held[0].__aexit__(None, None, None)
        if last is not None:
            mark = {"_dal": _iso(last[0]), "_id": last[1]}
        else:
            mark = {k: v for k, v in mark.items() if k.startswith("_")}
        state["voci"] = {**(state.get("voci") or {}), **mark}
        if stop:
            raise Fermo(stop)
        return {**mark, "lette": letti, "errori": errori, "sospette": sospette, "riprovate": riprovate}

    # --- dati macro --------------------------------------------------------------------------------------------------
    async def _dati_macro(self, now: datetime, state: dict[str, Any]) -> dict[str, Any]:
        async with self._sm() as s:
            try:
                ff = await gateway.prepare_source(s, "forexfactory")
            except SMTError as e:
                raise Fermo(_msg(e)) from None
        async with gateway.use_source(ff, self._sm, self._redis) as src:
            try:
                week = await src.week(now=now)  # type: ignore[attr-defined]
            except SourceError as e:
                raise Fermo(_msg(e)) from None
        due = macro.da_leggere(week.get("events") or [], now)
        if not due:
            return {"eventi": 0}
        async with self._sm() as s:
            rows = {r.chiave: r for r in await s.scalars(select(EsitoMacro).where(
                EsitoMacro.chiave.in_([macro.chiave(e) for e in due])))}
        seen = dict(state.get("dati_macro", {}).get("_notizie") or {})
        letti = trovati = 0
        llm_cm = llm = None
        try:
            for e in due:
                key = macro.chiave(e)
                row = rows.get(key)
                if row is not None and row.esito != "in_attesa":
                    continue
                t = macro.ora(e)
                ultimo = now + timedelta(seconds=OGNI_S["dati_macro"]) > t + macro.RITARDO_MAX
                base = {"chiave": key, "evento": e["title"][:200], "valuta": e["currency"][:8], "ora": t,
                        "consenso": (e.get("forecast") or None), "precedente": (e.get("previous") or None)}
                if await self._macro_fred(e, t, now, base):
                    trovati += 1
                    continue
                news = await self._notizie_macro(e, t, now)
                ids = [n[0] for n in news]
                if not news or seen.get(key) == ids:
                    await self._macro_store(base, {"esito": "non_trovato" if ultimo else "in_attesa"})
                    continue
                if llm is None:
                    prep = await self._prep("dati_macro")
                    llm_cm = gateway.use_source(prep, self._sm, self._redis)
                    llm = await llm_cm.__aenter__()
                testi = [n[1] for n in news]
                text, secs, refused = await self._ask(llm, macro.request_body(llm.model, e, testi))
                letti += 1
                seen[key] = ids
                extra: dict[str, Any] = {"modello": llm.model, "versione": macro.PROMPT_VERSION, "letto_at": now,
                                         "seconds": Decimal(str(round(secs, 2)))}
                try:
                    if refused:
                        raise ValueError(refused)
                    r = macro.parse_answer(text or "")
                except ValueError as err:
                    await self._macro_store(base, {**extra, "esito": "non_trovato" if ultimo else "in_attesa",
                                                   "errore": f"risposta non valida: {err}"[:300]})
                    continue
                if not macro.verifica(r.dato_testo, r.dato, testi):
                    why = "valore non trovato nelle notizie" if r.dato_testo else None
                    await self._macro_store(base, {**extra, "esito": "non_trovato" if ultimo else "in_attesa",
                                                   "errore": why})
                    continue
                needle = " ".join((r.dato_testo or "").split()).lower()
                fonte = next((n[0] for n in news if needle in " ".join(n[1].split()).lower()), None)
                await self._macro_store(base, {**extra, "esito": "ok", "uscito": r.dato, "uscito_testo": r.dato_testo,
                                               "rispetto_attese": macro.confronta(r.dato, e.get("forecast")),
                                               "pressione_tassi": r.pressione_tassi, "lettura": r.lettura or None,
                                               "news_id": fonte, "errore": None})
                trovati += 1
        finally:
            if llm_cm is not None:
                await llm_cm.__aexit__(None, None, None)
            keep = {k: v for k, v in seen.items() if k in {macro.chiave(e) for e in due}}
            state["dati_macro"] = {**(state.get("dati_macro") or {}), "_notizie": keep}
        return {"eventi": len(due), "letti": letti, "trovati": trovati}

    async def _macro_fred(self, e: dict[str, Any], t: datetime, now: datetime, base: dict[str, Any]) -> bool:
        """A US release FRED publishes: the value read by code, compared with the consensus, the rate pressure by the
        simple rule; no model. False (then the news) when there is no series, no key, FRED is down or not updated."""
        f = macro.fred_di(e)
        if f is None:
            return False
        try:
            async with self._sm() as s:
                prep = await gateway.prepare_source(s, "fred")
            async with gateway.use_source(prep, self._sm, self._redis) as src:
                got = await src.ultimo(f.serie, f.units)  # type: ignore[attr-defined]
        except (SMTError, SourceError):
            return False
        if got is None or not macro.aggiornata(got[0], t):
            return False
        uscito = macro.formatta(f, got[2], e.get("forecast"))
        rispetto = macro.confronta(uscito, e.get("forecast"))
        press = macro.pressione(f, rispetto)
        await self._macro_store(base, {
            "esito": "ok", "uscito": uscito, "uscito_testo": None, "rispetto_attese": rispetto,
            "pressione_tassi": press, "lettura": macro.lettura_codice(e, uscito, rispetto, press), "modello": None,
            "versione": f"fred:{f.serie}"[:32], "letto_at": now, "news_id": None, "errore": None})
        return True

    async def _notizie_macro(self, e: dict[str, Any], t: datetime, now: datetime) -> list[tuple[int, str]]:
        """(news id, «headline. text») of the news published after the release matching the event, oldest first."""
        rx = macro.termini(e["title"])
        if rx is None:
            return []
        async with self._sm() as s:
            rows = (await s.execute(
                select(NewsRow.id, NewsRow.title, NewsText.testo)
                .outerjoin(NewsText, NewsText.news_id == NewsRow.id)
                .where(NewsRow.published_at >= t - timedelta(minutes=1), NewsRow.published_at <= now)
                .order_by(NewsRow.published_at, NewsRow.id).limit(2000))).all()
        out = []
        for nid, title, testo in rows:
            if rx.search(title) or (testo and rx.search(testo[:600])):
                out.append((nid, f"{title}. {testo or ''}".strip()))
            if len(out) >= macro.MAX_NOTIZIE:
                break
        return out

    async def _macro_store(self, base: dict[str, Any], values: dict[str, Any]) -> None:
        async with self._sm() as s:
            row = await s.scalar(select(EsitoMacro).where(EsitoMacro.chiave == base["chiave"]))
            if row is None:
                row = EsitoMacro(**base, tentativi=0)
                s.add(row)
            row.tentativi = (row.tentativi or 0) + 1
            for k, v in values.items():
                setattr(row, k, v)
            await s.commit()

    # --- banche centrali ---------------------------------------------------------------------------------------------
    async def _get(self, http: httpx.AsyncClient, url: str, cache: dict) -> bytes | None:
        """The page or feed when robots.txt lets us read it (None otherwise); RITMO_S between requests."""
        if not await robots.consentito(http, url, cache, user_agent=USER_AGENT, timeout=HTTP_TIMEOUT_S):
            return None
        await asyncio.sleep(self._ritmo_s)
        r = await http.get(url, headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT_S, follow_redirects=True)
        r.raise_for_status()
        return r.content[:MAX_PAGINA]

    async def _banche_centrali(self, now: datetime, state: dict[str, Any]) -> dict[str, Any]:
        since = now - timedelta(days=BANCHE_GIORNI)
        cache: dict = {}
        nuovi = letti = errori = 0
        feed_errors: dict[str, str] = {}
        async with gateway.client_factory() as http:
            for feed in banche.FEEDS:
                try:
                    body = await self._get(http, feed.url, cache)
                    docs = banche.parse_feed(body, feed) if body is not None else []
                except Exception as e:  # noqa: BLE001  a feed that fails never stops the others
                    feed_errors[feed.codice] = type(e).__name__
                    continue
                values = [{"banca": d.banca, "tipo": d.tipo, "titolo": d.titolo, "link": d.link,
                           "pubblicato_at": d.pubblicato_at, "trovato_at": now}
                          for d in docs if d.pubblicato_at >= since]
                if values:
                    async with self._sm() as s:
                        ids = (await s.scalars(insert(NotaBanca).values(values).on_conflict_do_nothing(
                            constraint="uq_info_banche_link").returning(NotaBanca.id))).all()
                        await s.commit()
                    nuovi += len(ids)
            async with self._sm() as s:
                todo = list(await s.scalars(select(NotaBanca).where(
                    NotaBanca.esito.is_(None), NotaBanca.tentativi < BANCHE_TENTATIVI)
                    .order_by(NotaBanca.pubblicato_at).limit(BANCHE_PER_PASSAGGIO)))
            if todo:
                prep = await self._prep("banche_centrali", LETTURA_TIMEOUT_S)
                async with gateway.use_source(prep, self._sm, self._redis) as llm:
                    for doc in todo:
                        try:
                            body = await self._get(http, doc.link, cache)
                            if body is None:
                                raise ValueError("robots.txt non lo permette")
                            testo = await asyncio.to_thread(html_to_text, body.decode("utf-8", errors="replace"))
                        except Exception as e:  # noqa: BLE001  the page waits for the next pass
                            await self._banca_store(doc.id, {"tentativi": doc.tentativi + 1,
                                                             "errore": f"pagina non letta: {type(e).__name__}"},
                                                    last_try=doc.tentativi + 1 >= BANCHE_TENTATIVI)
                            errori += 1
                            continue
                        prev = await servizio.precedente_banca(self._sm, doc)
                        text, secs, refused = await self._ask(llm, banche.request_body(
                            llm.model, doc.banca, doc.titolo, testo, prev))
                        base = {"modello": llm.model, "versione": banche.PROMPT_VERSION, "letto_at": now,
                                "seconds": Decimal(str(round(secs, 2))), "tentativi": doc.tentativi + 1}
                        try:
                            if refused:
                                raise ValueError(refused)
                            r = banche.parse_answer(text or "", doc.tipo)
                        except ValueError as e:
                            await self._banca_store(doc.id, {**base, "esito": "errore",
                                                             "errore": f"risposta non valida: {e}"[:300]})
                            errori += 1
                            continue
                        await self._banca_store(doc.id, {**base, "esito": "ok", "tono": r.tono,
                                                         "decisione": r.decisione, "cosa_cambia": r.cosa_cambia,
                                                         "novita": r.novita, "errore": None})
                        letti += 1
        out: dict[str, Any] = {"nuovi": nuovi, "letti": letti, "errori": errori}
        if feed_errors:
            out["feed_non_letti"] = feed_errors
        return out

    async def _banca_store(self, doc_id: int, values: dict[str, Any], *, last_try: bool = False) -> None:
        if last_try:
            values = {**values, "esito": "errore"}
        async with self._sm() as s:
            await s.execute(NotaBanca.__table__.update().where(NotaBanca.id == doc_id).values(**values))
            await s.commit()

    # --- internal dealing --------------------------------------------------------------------------------------------
    async def _internal_dealing(self, now: datetime, state: dict[str, Any]) -> dict[str, Any]:
        prev = state.get("internal_dealing") if isinstance(state.get("internal_dealing"), dict) else {}
        letti: dict[str, str] = dict(prev.get("_letti") or {})
        since = now.date() - timedelta(days=INSIDER_GIORNI)
        letti = {k: v for k, v in letti.items() if (_d(v) or since) >= since}
        async with self._sm() as s:
            symbols = [x for x in await servizio.simboli_osservati(s) if sec_edgar.sec_symbol(x)]
            try:
                prep = await gateway.prepare_source(s, sec_edgar.SecEdgar.name)
            except SMTError as e:
                raise Fermo(_msg(e)) from None
        docs = operazioni = 0
        errors = 0
        async with gateway.use_source(prep, self._sm, self._redis) as src:
            for sym in symbols:
                if docs >= INSIDER_PER_PASSAGGIO:
                    break
                try:
                    _t, cik, _n = await src.lookup(sym)  # type: ignore[attr-defined]
                    filings = await src.filings(cik)  # type: ignore[attr-defined]
                except LookupError:
                    continue
                except SourceError as e:
                    raise Fermo(_msg(e)) from None
                for f in sec_edgar.pick_filings(filings, ("4",), sec_edgar.MAX_FILINGS_KEPT):
                    filed = _d(f.get("filed"))
                    url = insider.xml_link(str(f.get("link") or ""))
                    if filed is None or filed < since or url is None or url in letti:
                        continue
                    if docs >= INSIDER_PER_PASSAGGIO:
                        break
                    docs += 1
                    try:
                        body = (await src.document_text(url)).encode("utf-8")  # type: ignore[attr-defined]
                        ops = insider.parse_form4(body, url, filed)
                    except (SourceError, ValueError) as e:
                        log.info("informazioni: Form 4 %s not read (%s)", url, _msg(e))
                        errors += 1
                        continue
                    letti[url] = filed.isoformat()
                    if ops:
                        async with self._sm() as s:
                            await s.execute(insert(OperazioneInsider).values([
                                {**o.__dict__, "simbolo": sym, "letto_at": now} for o in ops])
                                .on_conflict_do_nothing(constraint="uq_info_insider_chiave"))
                            await s.commit()
                        operazioni += len(ops)
                    await job_tick()
        state["internal_dealing"] = {**prev, "_letti": letti}
        return {"titoli": len(symbols), "documenti": docs, "operazioni": operazioni, "errori": errors,
                "_letti": letti}

    # --- legami ------------------------------------------------------------------------------------------------------
    async def _legami(self, now: datetime, state: dict[str, Any]) -> dict[str, Any]:
        async with self._sm() as s:
            symbols = [x for x in await servizio.simboli_tenuti(s) if sec_edgar.sec_symbol(x)]
            done = {r.simbolo: r for r in await s.scalars(select(LetturaLegami))}
            try:
                sec = await gateway.prepare_source(s, sec_edgar.SecEdgar.name)
            except SMTError as e:
                raise Fermo(_msg(e)) from None
        async with gateway.use_source(sec, self._sm, self._redis) as src:
            for sym in symbols:
                try:
                    _t, cik, _n = await src.lookup(sym)  # type: ignore[attr-defined]
                    filings = sec_edgar.pick_filings(await src.filings(cik), LEGAMI_FORMS, 1)  # type: ignore[attr-defined]
                except LookupError:
                    continue
                except SourceError as e:
                    raise Fermo(_msg(e)) from None
                if not filings:
                    continue
                f = filings[0]
                prev = done.get(sym)
                same = prev is not None and prev.documento == f["link"]
                # read once; an invalid answer once more a day later (TENTATIVI), never a loop
                if same and not (prev.esito == "errore" and (prev.tentativi or 1) < TENTATIVI
                                 and prev.letto_at <= now - RIPROVA_DOPO):
                    continue
                try:
                    doc = await src.document_text(f["link"])  # type: ignore[attr-defined]
                    raw = await asyncio.to_thread(html_to_text, doc)  # up to 3 MB: off the worker's loop
                    indice = legami.indice_nomi(await src.tickers())  # type: ignore[attr-defined]
                except SourceError as e:
                    raise Fermo(_msg(e)) from None
                return await self._legami_uno(sym, f, raw, indice, now,
                                              (prev.tentativi or 1) + 1 if same else 1)  # type: ignore[union-attr]
        return {"titoli": len(symbols), "letti": 0}

    async def _legami_uno(self, sym: str, f: dict[str, Any], raw: str, indice: dict[str, str],
                          now: datetime, tentativi: int = 1) -> dict[str, Any]:
        testo = await asyncio.to_thread(legami.passaggi, raw)
        lettura: dict[str, Any] = {"simbolo": sym, "documento": f["link"], "letto_at": now, "tentativi": tentativi}
        found: dict[str, list[str]] = {r: [] for r in legami.RELAZIONI}
        if testo:
            prep = await self._prep("legami", LETTURA_TIMEOUT_S)
            async with gateway.use_source(prep, self._sm, self._redis) as llm:
                text, secs, refused = await self._ask(llm, legami.request_body(llm.model, sym, testo))
                lettura.update(modello=llm.model, seconds=Decimal(str(round(secs, 2))))
            try:
                if refused:
                    raise ValueError(refused)
                found = legami.parse_answer(text or "", testo)
            except ValueError as e:
                lettura.update(esito="errore", errore=f"risposta non valida: {e}"[:300], nomi=0)
                await self._legami_store(sym, lettura, [])
                return {"letti": 0, "errori": 1, "simbolo": sym}
        rows = [{"simbolo": sym, "relazione": rel, "nome": n, "legato": legami.ticker_di(n, indice),
                 "documento": f["link"], "data_documento": _d(f.get("filed")), "letto_at": now}
                for rel, names in found.items() for n in names]
        lettura.update(esito="ok", nomi=len(rows), errore=None)
        await self._legami_store(sym, lettura, rows)
        return {"letti": 1, "simbolo": sym, "nomi": len(rows)}

    async def _legami_store(self, sym: str, lettura: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        async with self._sm() as s:
            if lettura.get("esito") == "ok":
                await s.execute(delete(Legame).where(Legame.simbolo == sym))
                if rows:
                    await s.execute(insert(Legame).values(rows).on_conflict_do_nothing(constraint="uq_info_legami"))
            await s.execute(insert(LetturaLegami).values(**lettura).on_conflict_do_update(
                index_elements=["simbolo"], set_={k: v for k, v in lettura.items() if k != "simbolo"}))
            await s.commit()


def _sospette(rows: list[tuple[int, str, str | None]], done: set[int]) -> set[int]:
    """The news ids (not read yet) whose headline or text look like a rumour (`voci.sospetta`)."""
    return {nid for nid, title, testo in rows if nid not in done and voci.sospetta(title, testo)}


def _d(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None
