"""The worker job «documenti societari» (uso 6, spec 2026-12-11-documenti-societari-design), behind the startup gate.

Every CHECK_S, only when the master switch (`modello`, the `local_llm` connector) and `documenti` are on and the
model of the job `documenti` is chosen (none by default: then only the state says «nessun modello scelto», nothing is
asked, never another job's model):

1. the symbols that matter on the real-money accounts (`simboli_reali`: `brokers.tradability.relevant_symbols` over
   `real_money_portfolio_ids`: approved strategies' universes, their agents' watchlists, positions, open orders);
2. their new documents, dated within GIORNI_INDIETRO and without a card: SEC EDGAR's (`fonti.documenti_sec`, through
   the `sec_edgar` connector) and, with `documenti_ue` on, the European press releases of the feeds listed in
   `documenti.fonti_ue` (`fonti.documenti_ue`, robots.txt respected);
3. at most DOCUMENTI_PER_PASSAGGIO of them, newest first, read by the model: the useful text (`testo.sezioni`) in
   pieces of PEZZO_CARATTERI (at most MAX_PEZZI[tipo]), a question per piece and, with several pieces, a summary
   question; the card (`prompt.scheda`) stored once (`schede.store`).

The model not answering, or the switch turned off during a pass (checked before every question), ends the pass at once
(no row: the document is read again at the next pass); an answer that cannot be read is an `errore` row (never asked
again); a document whose text cannot be fetched waits for the next pass.
The model only reads and reports: nothing here writes orders, risk or anything else but its cards and its state.
State (`schede.STATE_KEY`): {esito, controllato_at, simboli, in_attesa, ultimo_giro: {at, letti, errori, secondi}}."""

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.documenti import fonti, prompt, schede, testo
from smtrading.documenti.fonti import Documento
from smtrading.newsllm import adesso, settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable, LocalLlm
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

LAVORO = "documenti"
CHECK_S = 300
GIORNI_INDIETRO = 45  # the last 10-Q of a quarter is always inside
DOCUMENTI_PER_PASSAGGIO = 3
# about 4,000 tokens: with the questions and the answer, inside the 8,192-token contexts of tools/windows/llm/config.yaml
PEZZO_CARATTERI = 16_000
MAX_PEZZI = {"10-K": 12, "10-Q": 8, "424B5": 2}
MAX_PEZZI_ALTRI = 4
LETTURA_TIMEOUT_S = 180.0  # a piece takes longer than a headline
NO_MODEL = "nessun modello scelto"

Simboli = Callable[[AsyncSession], Awaitable[list[str]]]


async def simboli_reali(session: AsyncSession) -> list[str]:
    """The symbols that matter on the real-money portfolios (the tradability check's definition)."""
    from smtrading.brokers.tradability import relevant_symbols
    from smtrading.portfolios.models import real_money_portfolio_ids

    ids = list(await session.scalars(real_money_portfolio_ids()))
    return await relevant_symbols(session, ids) if ids else []


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


@dataclasses.dataclass
class Giro:
    letti: int = 0
    errori: int = 0
    secondi: float = 0.0
    stop: str | None = None


class Spento(LlmUnavailable):
    """Switched off in the portal during a pass: the document under way is not stored, it is read again at the next."""


class DocumentiJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S,
                 simboli: Simboli = simboli_reali) -> None:
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._check_s = check_s
        self._simboli = simboli

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("documenti: tick failed", exc_info=True)
            await job_tick()
            await asyncio.sleep(self._check_s)

    async def _save(self, state: dict[str, Any]) -> None:
        async with self._sm() as s:
            await schede.save_state(s, state)
            await s.commit()

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            sw = await settings.load_switches(s)
            if not (sw[settings.MASTER] and sw["documenti"]):
                return None
            state = await schede.load_state(s)
            state["controllato_at"] = _iso(now)
            try:
                prep = await settings.prepare(s, LAVORO)
            except SMTError as e:
                if (e.details or {}).get("reason") != settings.NO_MODEL:
                    return None  # the connector went off meanwhile
                state["esito"] = NO_MODEL
                await schede.save_state(s, state)
                await s.commit()
                return {"esito": NO_MODEL}
            symbols = await self._simboli(s)
            feeds = await schede.fonti_ue(s) if sw["documenti_ue"] else {}
        prep = dataclasses.replace(prep, config={**prep.config, "timeout_s": max(
            LocalLlm(prep.config, None).timeout_s, LETTURA_TIMEOUT_S)})  # type: ignore[arg-type]
        giro = Giro()
        todo, waiting, sec_prep = await self._candidates(symbols, feeds, now)
        if todo:
            await self._read(prep, sec_prep, todo, giro, now)
        state.update({"esito": giro.stop or "ok", "simboli": len(symbols),
                      "in_attesa": max(0, waiting - giro.letti - giro.errori),
                      "ultimo_giro": {"at": _iso(now), "letti": giro.letti, "errori": giro.errori,
                                      "secondi": round(giro.secondi, 1)}})
        await self._save(state)
        return {"esito": state["esito"], "letti": giro.letti, "errori": giro.errori}

    async def _candidates(self, symbols: list[str], feeds: dict[str, list[str]],
                          now: datetime) -> tuple[list[Documento], int, gateway.Prepared | None]:
        since = (now - timedelta(days=GIORNI_INDIETRO)).date()
        docs: list[Documento] = []
        sec_prep = None
        if any(fonti.sec_edgar.sec_symbol(x) for x in symbols):
            async with self._sm() as s:
                try:
                    sec_prep = await gateway.prepare_source(s, fonti.SEC)
                except SMTError:
                    sec_prep = None  # the connector is off: SEC waits
            if sec_prep is not None:
                try:
                    async with gateway.use_source(sec_prep, self._sm, self._redis) as src:
                        for sym in symbols:
                            try:
                                docs += await fonti.documenti_sec(src, sym, since)
                            except SMTError:
                                raise  # the connector refused (rate limit): SEC waits for the next pass
                            except Exception as e:  # noqa: BLE001  one symbol never stops the others
                                log.info("documenti: filings of %s not read (%s)", sym, type(e).__name__)
                except SMTError as e:
                    log.info("documenti: SEC EDGAR not read (%s)", e.message)
        if feeds:
            robots: dict = {}
            since_ts = datetime.combine(since, datetime.min.time(), tzinfo=UTC)
            async with gateway.client_factory() as http:
                for sym in symbols:
                    if feeds.get(sym.upper()):
                        docs += await fonti.documenti_ue(http, sym, feeds[sym.upper()], since_ts, robots)
        async with self._sm() as s:
            seen = await schede.known(s, docs)
        unique: dict[tuple[str, str], Documento] = {}
        for d in docs:
            if (d.fonte, d.chiave) not in seen:
                unique.setdefault((d.fonte, d.chiave), d)
        new = sorted(unique.values(), key=lambda d: d.data, reverse=True)
        return new[:DOCUMENTI_PER_PASSAGGIO], len(new), sec_prep

    async def _text(self, doc: Documento, sec_prep: gateway.Prepared | None) -> str:
        if doc.fonte == fonti.SEC:
            if sec_prep is None:  # never: a SEC document was found through the connector
                raise RuntimeError("sec_edgar not prepared")
            async with gateway.use_source(sec_prep, self._sm, self._redis) as src:
                return await fonti.testo_sec(src, doc)
        async with gateway.client_factory() as http:
            return await fonti.testo_ue(http, doc)

    async def _read(self, prep: gateway.Prepared, sec_prep: gateway.Prepared | None, todo: list[Documento],
                    giro: Giro, now: datetime) -> None:
        await adesso.inizia(self._redis, LAVORO, totale=len(todo))
        try:
            async with gateway.use_source(prep, self._sm, self._redis) as llm:
                for i, doc in enumerate(todo):
                    await adesso.avanza(self._redis, LAVORO, fatti=i, fase=f"{doc.simbolo} {doc.tipo}")
                    try:
                        text = await self._text(doc, sec_prep)
                    except Exception as e:  # noqa: BLE001  the document waits for the next pass
                        log.info("documenti: text of %s %s not read (%s)", doc.simbolo, doc.link,
                                 type(e).__name__)
                        continue
                    try:
                        await self._one(llm, doc, text, giro)  # type: ignore[arg-type]
                    except (LlmUnavailable, SMTError) as e:
                        giro.stop = str(getattr(e, "message", None) or e)[:300]
                        log.info("documenti: %s; the rest at the next pass", giro.stop)
                        break
        except SMTError as e:  # never expected (failures are caught above)
            giro.stop = str(e.message)[:300]
        finally:
            await adesso.finisci(self._redis, LAVORO)

    async def _acceso(self) -> bool:
        async with self._sm() as s:
            sw = await settings.load_switches(s)
        return sw[settings.MASTER] and sw["documenti"]

    async def _ask(self, llm: LocalLlm, body: dict[str, Any], giro: Giro) -> str:
        if not await self._acceso():  # a pass can last many minutes: the switch stops it at the next question
            raise Spento("spento durante il giro")
        text, secs = await llm.chat(body)
        giro.secondi += secs
        await job_tick()  # a long reading is not a frozen job («Salute del sistema»)
        return text

    async def _one(self, llm: LocalLlm, doc: Documento, raw_text: str, giro: Giro) -> None:
        """Reads one document and stores its card (ok or errore); LlmUnavailable / SMTError leave to the caller."""
        model = llm.model
        base = {"modello": model, "versione": prompt.version_of(model)}
        norm = testo.normalizza(raw_text)
        tipo = doc.tipo.upper().removesuffix("/A")
        parts = testo.pezzi(testo.sezioni(raw_text, tipo), PEZZO_CARATTERI, MAX_PEZZI.get(tipo, MAX_PEZZI_ALTRI))
        if not parts:
            await self._store(doc, {**base, "esito": "errore", "errore": "documento senza testo"}, giro)
            return
        started = giro.secondi
        letture: list[prompt.Lettura] = []
        try:
            for i, part in enumerate(parts, 1):
                answer = await self._ask(llm, prompt.request_pezzo(model, doc.meta(), part, i, len(parts)), giro)
                try:
                    letture.append(prompt.parse_pezzo(answer))
                except ValueError as e:
                    log.info("documenti: piece %d of %s not readable (%s)", i, doc.link, e)
        except LlmRejected as e:
            if await llm.serves_model() is not True:  # llama-swap does not serve the model: a config to fix
                raise llm._fail(f"{e}: modello «{model}» non configurato in llama-swap") from None
            await self._store(doc, {**base, "esito": "errore", "errore": f"richiesta rifiutata dal modello ({e})",
                                    "parti": len(parts)}, giro)
            return
        if not letture:
            await self._store(doc, {**base, "esito": "errore", "errore": "risposte non valide", "parti": len(parts)},
                              giro)
            return
        sintesi = None
        if len(parts) > 1:
            fatti, _ = prompt.fatti_verificati(letture, norm)
            flags = prompt.allarmi(letture, norm, tipo, doc.voci)
            try:
                sintesi = prompt.parse_sintesi(await self._ask(
                    llm, prompt.request_sintesi(model, doc.meta(), fatti, flags), giro))
            except (ValueError, LlmRejected):
                sintesi = None  # the first piece's impact stands
        card = prompt.scheda(letture, norm, tipo, doc.voci, sintesi)
        await self._store(doc, {**base, "esito": "ok", "impatto": card["impatto"], "scheda": card,
                                "parti": len(parts),
                                "secondi": Decimal(str(round(giro.secondi - started, 2)))}, giro)

    async def _store(self, doc: Documento, values: dict[str, Any], giro: Giro) -> None:
        rid = await schede.store(self._sm, doc, values)
        if rid is None:
            return
        if values["esito"] == "ok":
            giro.letti += 1
        else:
            giro.errori += 1

