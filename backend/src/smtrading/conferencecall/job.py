"""The worker job «conference call» (uso n. 8, behind the startup gate): every CHECK_S

1. the GPU page's master switch (`modello`, the `local_llm` connector) or the job's switch (`conference_call`) off
   → nothing at all, no call to the PC (state «spento»);
2. no model chosen for the lavoro `conference_call` → nothing (state «modello_non_scelto»): never another job's model;
3. the source `sec_edgar` on → at most one search an hour (SEC_EVERY_S) for transcripts filed by the symbols with an
   earnings event in the last SEC_DAYS days (`calendar_events`, at most SEC_MAX_SYMBOLS), new ones queued;
4. ONE call per tick, the oldest the job can work on (`servizio.prossima`; audio only with the ASR available):
   audio → download (`fonti.scarica`) → speech-to-text; text URL → download → text; the transcript is stored at
   once (never transcribed again), then the summary (`riassunto.riassumi`, LLM_TIMEOUT_S a request) → `pronta`.

Failures: a refused URL, a failed download or a document without text → `errore` at once (the owner sees why); an
ASR or model that does not answer → the call stays in the queue, not an attempt, and no call is worked on for
RETRY_PAUSE_S; an answer that cannot be read or a
request refused by llama-swap → one attempt, `errore` after MAX_TENTATIVI.

State (`settings.STATE_KEY`): {stato: spento | modello_non_scelto | attivo, modello, asr {configurato, disponibile,
errore}, pausa_fino, ultimo_giro_sec_at, sec {simboli, trovate, errori}, ultima_call {id, simbolo, esito, at, errore},
in_coda, aggiornato_at}. Nothing raises out of `run`."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading import smmesh
from smtrading.common.errors import SMTError
from smtrading.conferencecall import fonti, riassunto, servizio
from smtrading.conferencecall import settings as cc
from smtrading.conferencecall.asr import AsrClient, AsrUnavailable
from smtrading.conferencecall.models import ConferenceCall
from smtrading.datasources import gateway
from smtrading.datasources.base import SourceError
from smtrading.newsllm import settings as llm
from smtrading.newsllm.client import LlmRejected, LlmUnavailable, LocalLlm
from smtrading.storico.dati_models import CalendarEventRow
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CHECK_S = 120
SEC_EVERY_S = 3600
SEC_DAYS = 5
SEC_MAX_SYMBOLS = 20
LLM_TIMEOUT_S = 300.0
RETRY_PAUSE_S = 600  # after the PC did not answer midway: no call worked on for 10 minutes (no 300 MB re-downloads)


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def _ts(v: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None
    return t if t is None or t.tzinfo else t.replace(tzinfo=UTC)


class _Retry(Exception):
    """The call stays in the queue (no attempt counted)."""


class ConferenceCallJob:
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
            log.warning("conference call job: tick failed", exc_info=True)
            return None

    async def _save_state(self, state: dict[str, Any]) -> None:
        async with self._sm() as s:
            state["in_coda"] = await servizio.in_coda(s)
            await cc.save_state(s, state)
            await s.commit()

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            sw = await llm.load_switches(s)
            model = (await llm.load_models(s))[cc.LAVORO]
            sources = await cc.load_fonti(s)
            asr_cfg = await cc.load_asr(s)
            # the bus of the GPU (None: off, llama-swap as before; on and unusable: an error, never llama-swap)
            mesh, mesh_errore = await smmesh.carica(s)
            state = await cc.load_state(s)
        state["aggiornato_at"] = _iso(now)
        if not (sw[llm.MASTER] and sw[cc.SWITCH]):
            state["stato"] = "spento"
            await self._save_state(state)
            return None
        if model is None:
            state["stato"] = "modello_non_scelto"
            await self._save_state(state)
            return None
        state["stato"], state["modello"] = "attivo", model
        result: dict[str, Any] = {}
        last_sec = _ts(state.get("ultimo_giro_sec_at"))
        if sources["sec_edgar"] and (last_sec is None or now - last_sec >= timedelta(seconds=SEC_EVERY_S)):
            state["sec"] = await self._sec(now)
            state["ultimo_giro_sec_at"] = _iso(now)
        async with gateway.client_factory() as http:
            asr = AsrClient(asr_cfg, http, self._redis, mesh=mesh, mesh_errore=mesh_errore)
            async with self._sm() as s:
                needs_asr = await servizio.audio_in_coda(s)
            if needs_asr:
                state["asr"] = await asr.stato()
            else:
                state["asr"] = {"configurato": asr.configurato, "disponibile": None, "errore": None}
            pause = _ts(state.get("pausa_fino"))
            async with self._sm() as s:
                row = None if pause and now < pause else await servizio.prossima(
                    s, con_asr=bool(state["asr"]["disponibile"]))
            if row is not None:
                esito, errore, pausa = await self._elabora(row, http, asr, model, now)
                state["ultima_call"] = {"id": row.id, "simbolo": row.symbol, "esito": esito, "at": _iso(now),
                                        "errore": errore}
                state["pausa_fino"] = _iso(now + timedelta(seconds=RETRY_PAUSE_S)) if pausa else None
                result = {"elaborata": row.id, "esito": esito}
        await self._save_state(state)
        return result

    async def _elabora(self, row: ConferenceCall, http: Any, asr: AsrClient, model: str,
                       now: datetime) -> tuple[str, str | None, bool]:
        """(esito: pronta | in_coda | errore, the error's text, whether the PC did not answer: pause)."""
        text = row.trascrizione
        try:
            if text is None:
                text = await self._trascrivi(row, http, asr, now)
            card = await self._riassumi(row.symbol, text, http, model)
        except fonti.FonteError as e:
            await self._update(row.id, stato="errore", errore=str(e)[:300])
            return "errore", str(e), False
        except _Retry as e:
            await self._update(row.id, errore=str(e)[:300])
            return "in_coda", str(e), True
        except (ValueError, LlmRejected) as e:
            msg = f"risposta del modello non valida ({e})"[:300]
            tentativi = row.tentativi + 1
            stato = "errore" if tentativi >= servizio.MAX_TENTATIVI else "in_coda"
            await self._update(row.id, stato=stato, errore=msg, tentativi=tentativi)
            return stato, msg, False
        await self._update(row.id, stato="pronta", errore=None, scheda=card, modello_llm=model, riassunta_at=now)
        return "pronta", None, False

    async def _trascrivi(self, row: ConferenceCall, http: Any, asr: AsrClient, now: datetime) -> str:
        url = row.origine_url or ""
        if row.ingresso == "audio":
            data, _ctype = await fonti.scarica(http, url, max_bytes=fonti.MAX_AUDIO_BYTES)
            name = urlsplit(url).path.rsplit("/", 1)[-1] or "audio"
            try:
                text = await asr.trascrivi(data, name)
            except AsrUnavailable as e:
                raise _Retry(str(e)) from None
            how, asr_model = "asr", asr.config.model
        elif row.ingresso == "testo_url":
            data, ctype = await fonti.scarica(http, url, max_bytes=fonti.MAX_TEXT_BYTES)
            text, how, asr_model = fonti.testo_da(data, ctype, url), "testo", None
        else:
            raise fonti.FonteError("trascrizione mancante")
        text = text[:servizio.MAX_TESTO_CHARS]
        await self._update(row.id, trascrizione=text, trascrizione_da=how, modello_asr=asr_model, trascritta_at=now)
        return text

    async def _riassumi(self, symbol: str, text: str, http: Any, model: str) -> dict[str, Any]:
        async with self._sm() as s:
            try:
                prep = await llm.prepare(s, cc.LAVORO)
            except SMTError as e:
                raise _Retry(e.message) from None
        config = {**prep.config, "model": model, "timeout_s": LLM_TIMEOUT_S}
        src = gateway.build(LocalLlm, config, http, self._redis)  # its turn on the card (newsllm.regista)

        async def chat(body: dict[str, Any]) -> str:
            try:
                answer, _secs = await src.chat(body)  # type: ignore[attr-defined]
            except LlmUnavailable as e:
                raise _Retry(str(e)) from None
            return answer

        return await riassunto.riassumi(chat, model, symbol, text)

    async def _update(self, call_id: int, **values: Any) -> None:
        async with self._sm() as s:
            r = await s.get(ConferenceCall, call_id)
            if r is None:
                return
            for k, v in values.items():
                setattr(r, k, v)
            r.aggiornata_at = self._clock()
            await s.commit()

    async def _sec(self, now: datetime) -> dict[str, Any]:
        """One search of SEC EDGAR; {simboli, trovate, errori}."""
        since = (now - timedelta(days=SEC_DAYS)).date()
        async with self._sm() as s:
            symbols = list((await s.scalars(
                select(CalendarEventRow.symbol).where(
                    CalendarEventRow.kind == "earnings", CalendarEventRow.symbol.is_not(None),
                    CalendarEventRow.event_date >= since, CalendarEventRow.event_date <= now.date())
                .group_by(CalendarEventRow.symbol).order_by(CalendarEventRow.symbol).limit(SEC_MAX_SYMBOLS))).all())
            try:
                prep = await gateway.prepare_source(s, "sec_edgar")
            except SMTError:
                return {"simboli": len(symbols), "trovate": 0, "errori": 0, "nota": "connettore SEC spento"}
        found = errors = 0
        for sym in symbols:
            try:
                async with gateway.use_source(prep, self._sm, self._redis) as edgar:
                    hits = await fonti.trascrizioni_sec(edgar, sym, since)
            except (SMTError, SourceError, LookupError, fonti.FonteError):
                errors += 1
                continue
            for h in hits:
                async with self._sm() as s:
                    _row, new = await servizio.richiedi(s, symbol=sym, fonte="sec_edgar", testo=h["testo"],
                                                        origine_url=h["url"], richiesta_da="sec_edgar")
                    await s.commit()
                found += int(new)
        return {"simboli": len(symbols), "trovate": found, "errori": errors}
