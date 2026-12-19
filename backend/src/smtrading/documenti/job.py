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

With `documenti_pdf` on (E22, off by default) a press release brings the PDFs of results it links (`fonti.link_pdf`,
opened by `pdf` in a child process with limits and no file, network or other process; only words that can be seen;
a fault that may be ours is tried again for TENTATIVI_PDF passes): their text joins the document's (a page that looks like instructions
to a machine is left out), and at most pdf.MAX_IMMAGINI pages per document without text, slides or with a large figure
are read by the model of the job `visione` (`visione`), within VISIONE_MAX_S. Those figures stay apart in the card,
marked as not verified. No vision model, or one that does not answer, costs the pictures only: the text is read as
always.

The model not answering, or the switch turned off during a pass (checked before every question), ends the pass at once
(no row: the document is read again at the next pass); an answer that cannot be read is an `errore` row (never asked
again); a document whose text cannot be fetched waits for the next pass.
The model only reads and reports: nothing here writes orders, risk or anything else but its cards and its state.
State (`schede.STATE_KEY`): {esito, controllato_at, simboli, in_attesa, ultimo_giro: {at, letti, errori, secondi}}."""

import asyncio
import contextlib
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.documenti import fonti, pdf, prompt, schede, testo, visione
from smtrading.documenti.fonti import Documento
from smtrading.newsllm import adesso, settings
from smtrading.newsllm.client import GpuOccupata, LlmRejected, LlmUnavailable, LocalLlm
from smtrading.protezione import schemi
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
VISIONE = "visione"
VISIONE_MAX_S = 600.0  # of a document's pictures
MAX_PEZZI_PDF = 8
MAX_FATTI_IMMAGINE = 40
TENTATIVI_PDF = 5  # passes that try again a PDF not read for a fault that may be ours (pdf.PdfGuasto)
AVVISO_IMMAGINE = ("letti da immagine, non verificati: cifre ed etichette possono essere sbagliate, controllare il "
                   "documento prima di usarli")
SOLO_IMMAGINI = "Documento di sole immagini: valori letti e non verificati, nessun giudizio"

Simboli = Callable[[AsyncSession], Awaitable[list[str]]]


async def simboli_reali(session: AsyncSession) -> list[str]:
    """The symbols that matter on the real-money portfolios (the tradability check's definition)."""
    from smtrading.brokers.tradability import relevant_symbols
    from smtrading.portfolios.models import real_money_portfolio_ids

    ids = list(await session.scalars(real_money_portfolio_ids()))
    return await relevant_symbols(session, ids) if ids else []


def _paziente(prep: gateway.Prepared) -> gateway.Prepared:
    return dataclasses.replace(prep, config={**prep.config, "timeout_s": max(
        LocalLlm(prep.config, None).timeout_s, LETTURA_TIMEOUT_S)})  # type: ignore[arg-type]


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


@dataclasses.dataclass
class Giro:
    letti: int = 0
    errori: int = 0
    secondi: float = 0.0
    stop: str | None = None
    pdf: int = 0
    immagini: int = 0
    senza_immagini: str | None = None  # why the pictures are not read (the rest of the pass does not ask again)
    occupata: bool = False  # … because the card was busy: it passes by itself


@dataclasses.dataclass
class Allegato:
    """A PDF of a document: its pages, or why it was not read."""
    link: str
    letto: pdf.Pdf | None = None
    errore: str | None = None
    trattenute: int = 0  # pages that look like instructions to a machine

    def dto(self) -> dict[str, Any]:
        out: dict[str, Any] = {"link": self.link, "pagine": self.letto.totale if self.letto else None,
                               "pagine_trattenute": self.trattenute}
        if self.letto:  # what is missing is said, only when something is
            mancano = len(self.letto.non_lette) + max(0, self.letto.totale - pdf.MAX_PAGINE)
            out |= {k: v for k, v in (("pagine_non_aperte", mancano), ("testo_troncato", self.letto.troncato),
                                      ("parole_invisibili", self.letto.parole_invisibili)) if v}
        return out | ({"errore": self.errore} if self.errore else {})


@dataclasses.dataclass
class Contenuto:
    testo: str
    allegati: list[Allegato] = dataclasses.field(default_factory=list)


def _unisci(html: str, allegati: list[Allegato]) -> str:
    """The document's text with its PDFs' pages after it: a page that looks like instructions is emptied (no picture
    either), a line the document already has is not repeated (a press release and its PDF are often the same text),
    and the PDFs' text stops at pdf.MAX_TESTO."""
    text = testo.html_to_text(html) if html else ""
    parts, gia, restano = [text], testo.normalizza(text), pdf.MAX_TESTO
    for a in allegati:
        for p in a.letto.pagine if a.letto else []:
            if restano <= 0 and p.testo.strip():
                a.letto.troncato = True  # type: ignore[union-attr]
                if p.immagine is None:
                    continue  # nobody reads it: nothing to check
            if schemi.controlla(p.testo):
                p.testo, p.immagine, p.da_vedere = "", None, False
                a.trattenute += 1
                continue
            for x in p.testo.splitlines():
                r = " ".join(x.split())
                if not r or (len(r) >= testo.MIN_QUOTE_CHARS and testo.normalizza(r) in gia):
                    continue
                if len(r) > restano:
                    restano, a.letto.troncato = 0, True  # type: ignore[union-attr]
                    break
                parts.append(r)
                restano -= len(r) + 1
    return "\n".join(x for x in parts if x)


async def contenuto(html: str, allegati: list[Allegato]) -> Contenuto:
    """In a thread: the worker's loop checks the synthetic stops meanwhile (test_documenti_unisci measures it)."""
    return Contenuto(await asyncio.to_thread(_unisci, html, allegati), allegati)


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
        self._guasti: dict[str, int] = {}  # document link: passes with a PDF not read for a fault (pdf.PdfGuasto)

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
            giro = Giro()
            con_pdf, occhi = sw["documenti_pdf"], None
            if con_pdf:
                try:
                    occhi = _paziente(await settings.prepare(s, VISIONE))
                except SMTError:
                    giro.senza_immagini = "nessun modello scelto per le immagini"
        prep = _paziente(prep)
        todo, waiting, sec_prep = await self._candidates(symbols, feeds, now)
        if todo:
            await self._read(prep, sec_prep, todo, giro, occhi, con_pdf)
        state.update({"esito": giro.stop or "ok", "simboli": len(symbols),
                      "in_attesa": max(0, waiting - giro.letti - giro.errori),
                      "ultimo_giro": {"at": _iso(now), "letti": giro.letti, "errori": giro.errori,
                                      "secondi": round(giro.secondi, 1)}})
        if not con_pdf:
            state.pop("pdf", None)
        elif todo or "pdf" not in state:
            state["pdf"] = {"letti": giro.pdf, "pagine_immagine": giro.immagini, "motivo": giro.senza_immagini}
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

    async def _text(self, doc: Documento, sec_prep: gateway.Prepared | None, con_pdf: bool) -> Contenuto:
        if doc.fonte == fonti.SEC:
            if sec_prep is None:  # never: a SEC document was found through the connector
                raise RuntimeError("sec_edgar not prepared")
            async with gateway.use_source(sec_prep, self._sm, self._redis) as src:
                return Contenuto(await fonti.testo_sec(src, doc))
        if not con_pdf:
            async with gateway.client_factory() as http:
                return Contenuto(await fonti.testo_ue(http, doc))
        if fonti.e_pdf(doc.link):
            html, links = "", [doc.link]
        else:
            async with gateway.client_factory() as http:
                html = await fonti.pagina_ue(http, doc)
            links = await asyncio.to_thread(fonti.link_pdf, html, doc.link, doc.data)
        allegati: list[Allegato] = []
        robots: dict = {}
        restano = pdf.MAX_IMMAGINI
        async with fonti.client_pdf() as http:
            for link in links:
                try:
                    letto = await pdf.leggi(await fonti.scarica_pdf(http, link, doc.link, robots),
                                            max_immagini=restano)
                except pdf.PdfNonScaricato as e:
                    if link == doc.link:
                        raise  # the document itself: at the next pass
                    allegati.append(Allegato(link, errore=str(e)))
                except pdf.PdfGuasto as e:
                    self._guasti[doc.link] = n = self._guasti.get(doc.link, 0) + 1
                    log.warning("documenti: %s not read, time %d of %d (%s)", link, n, TENTATIVI_PDF, e)
                    if n < TENTATIVI_PDF:
                        raise  # the whole document at the next pass: its card is written once
                    allegati.append(Allegato(link, errore=str(e)))
                except pdf.PdfNonLeggibile as e:
                    allegati.append(Allegato(link, errore=str(e)))
                else:
                    restano -= sum(p.immagine is not None for p in letto.pagine)
                    allegati.append(Allegato(link, letto))
                await job_tick()
        return await contenuto(html, allegati)

    async def _read(self, prep: gateway.Prepared, sec_prep: gateway.Prepared | None, todo: list[Documento],
                    giro: Giro, occhi: gateway.Prepared | None, con_pdf: bool) -> None:
        await adesso.inizia(self._redis, LAVORO, totale=len(todo))
        try:
            # the vision model inside: the text model's outcome is the last one written on the connector
            async with (gateway.use_source(prep, self._sm, self._redis) as llm,
                        gateway.use_source(occhi, self._sm, self._redis) if occhi
                        else contextlib.nullcontext() as vista):
                for i, doc in enumerate(todo):
                    await adesso.avanza(self._redis, LAVORO, fatti=i, fase=f"{doc.simbolo} {doc.tipo}")
                    try:
                        cont = await self._text(doc, sec_prep, con_pdf)
                    except Exception as e:  # noqa: BLE001  the document waits for the next pass
                        log.info("documenti: text of %s %s not read (%s)", doc.simbolo, doc.link,
                                 type(e).__name__)
                        continue
                    try:
                        await self._one(llm, doc, cont, giro, vista)  # type: ignore[arg-type]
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

    async def _immagini(self, vista: LocalLlm | None, allegati: list[Allegato], giro: Giro) -> dict[str, Any] | None:
        """What the vision model reads of the PDFs' pictures, for the card; None when no page needs eyes. Only Spento
        leaves: any other failure costs the pictures not read yet."""
        pagine = [(a, p) for a in allegati if a.letto for p in a.letto.pagine if p.da_vedere]
        if not pagine:
            return None
        lette = scartati = 0
        motivo = None
        fatti: list[dict[str, Any]] = []
        inizio = giro.secondi
        for a, p in pagine:
            if p.immagine is None:
                motivo = motivo or "troppe pagine"
                continue
            if vista is None or giro.senza_immagini:
                motivo = giro.senza_immagini
                break
            if giro.secondi - inizio >= VISIONE_MAX_S:
                motivo = "tempo finito"
                break
            async with self._sm() as s:
                if not (await settings.load_switches(s))["documenti_pdf"]:
                    giro.senza_immagini = motivo = "spento durante il giro"
                    break
            try:
                answer = await self._ask(vista, visione.request_pagina(vista.model, p.immagine), giro)
                r = visione.parse_pagina(answer, p.n, p.testo)
            except Spento:
                raise
            except visione.Sospetta:
                a.trattenute += 1
                continue
            except (LlmRejected, ValueError) as e:
                motivo = "risposta non valida"
                log.info("documenti: page %d of %s not read (%s)", p.n, a.link, type(e).__name__)
                continue
            except (LlmUnavailable, SMTError) as e:
                giro.occupata = isinstance(e, GpuOccupata)
                giro.senza_immagini = motivo = str(getattr(e, "message", None) or e)[:200]
                log.info("documenti: pictures not read: %s", motivo)
                break
            lette += 1
            giro.immagini += 1
            scartati += r.ambigui + r.non_trovati
            fatti += [{**f, "file": a.link} for f in r.fatti]
        tenute = sum(a.trattenute for a in allegati)
        non_lette = sum(p.da_vedere for a in allegati if a.letto for p in a.letto.pagine) - lette
        return {"avviso": AVVISO_IMMAGINE, "modello": vista.model if vista else None, "pagine_lette": lette,
                "pagine_non_lette": max(0, non_lette), "pagine_trattenute": tenute, "valori_scartati": scartati,
                **({"motivo": motivo} if motivo else {}), "fatti": fatti[:MAX_FATTI_IMMAGINE]}

    async def _one(self, llm: LocalLlm, doc: Documento, cont: Contenuto, giro: Giro,
                   vista: LocalLlm | None = None) -> None:
        """Reads one document and stores its card (ok or errore); LlmUnavailable / SMTError leave to the caller."""
        model = llm.model
        base = {"modello": model, "versione": prompt.version_of(model)}
        raw_text, allegati = cont.testo, cont.allegati
        giro.pdf += sum(a.letto is not None for a in allegati)
        norm = testo.normalizza(raw_text)
        tipo = doc.tipo.upper().removesuffix("/A")
        parts = testo.pezzi(testo.sezioni(raw_text, tipo), PEZZO_CARATTERI,
                            MAX_PEZZI_PDF if any(a.letto for a in allegati) else MAX_PEZZI.get(tipo, MAX_PEZZI_ALTRI))
        started = giro.secondi
        # the pictures first: one change of model on the card, not two
        immagini = await self._immagini(vista, allegati, giro)
        extra = {**({"allegati": [a.dto() for a in allegati]} if allegati else {}),
                 **({"letti_da_immagine": immagini} if immagini else {})}
        if not parts:
            if immagini and immagini["fatti"]:
                card = prompt.scheda([], "", tipo, doc.voci, ("neutro", SOLO_IMMAGINI))
                await self._store(doc, {**base, "esito": "ok", "impatto": "neutro", "scheda": {**card, **extra},
                                        "parti": immagini["pagine_lette"],
                                        "secondi": Decimal(str(round(giro.secondi - started, 2)))}, giro)
                return
            if immagini and giro.occupata:
                log.info("documenti: %s is all pictures and the card is busy: at the next pass", doc.link)
                return
            perche = next((a.errore for a in allegati if a.errore), None) or (immagini or {}).get("motivo")
            await self._store(doc, {**base, "esito": "errore", "errore":
                                    f"documento senza testo{f': {perche}' if perche else ''}"[:300]}, giro)
            return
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
        await self._store(doc, {**base, "esito": "ok", "impatto": card["impatto"], "scheda": {**card, **extra},
                                "parti": len(parts),
                                "secondi": Decimal(str(round(giro.secondi - started, 2)))}, giro)

    async def _store(self, doc: Documento, values: dict[str, Any], giro: Giro) -> None:
        rid = await schede.store(self._sm, doc, values)
        self._guasti.pop(doc.link, None)
        if rid is None:
            return
        if values["esito"] == "ok":
            giro.letti += 1
        else:
            giro.errori += 1

