"""The night of the «Ricerca notturna» (the `ricerca` container; DB and Redis only).

Inside the window (`soglie.in_finestra`) the night's row (`ricerca_notti`, the Rome date it started) is opened or
taken up again after a restart; the tries older than PRUNE_GIORNI are pruned; the families are planned
(`pianifica`): messa a punto first, then the suggested ones, then the new combinations; within each group never
tried first, then the longest untried; a family already stored tonight is skipped (resumable), and so is one with a
«non funziona» verdict of the last SALTA_NON_FUNZIONA_GIORNI days unless its symbols changed. A night with no new
combination to try says so, and why, in its `avvisi` (the page and the morning report).

Each family's data is read here (bars cached for the night) and evaluated in a process pool (`valuta.valuta_famiglia`,
pure); at most `processi()` families are in flight (PROCESSI, PROCESSI_CEDUTI while the regista della scheda reports
a model on the CPU), re-read after every result. A family is stored whole in one transaction (`salva`): its tries,
its cumulative Sharpe sums, its verdict and, when it passes, a candidate `in_attesa` — unless its positions correlate
MAX_CORRELAZIONE or more with an active strategy or a live candidate («doppione»). At the window's end the pool is
terminated: the families in flight are lost and redone the next night (`interrotta`)."""

import asyncio
import logging
import multiprocessing
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.backtest import combinata, strategies
from smtrading.common.errors import SMTError
from smtrading.instruments.models import Instrument
from smtrading.marketdata.types import Bar
from smtrading.mcp.dto import to_jsonable
from smtrading.ricerca import dati as dati_mod
from smtrading.ricerca import soglie, spazio, valuta
from smtrading.ricerca.models import (
    CANDIDATA,
    IN_ATTESA,
    INSUFFICIENTE,
    NON_FUNZIONA,
    VIVE,
    RicercaCandidata,
    RicercaFamiglia,
    RicercaNotte,
    RicercaProva,
    nuova_ref,
)
from smtrading.signals.service import EXECUTION_KEYS, approved_strategies

log = logging.getLogger("smtrading.ricerca")
POLL_S = 1.0


def _b(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v or "")


async def processi(redis: Any) -> int:
    """PROCESSI_CEDUTI while the regista reports a model spilling onto the CPU, else PROCESSI (no regista, no
    Redis, any error: PROCESSI)."""
    if redis is None:
        return soglie.PROCESSI
    try:
        raw = {_b(k): _b(v) for k, v in (await redis.hgetall(soglie.REGISTA_SCHEDA) or {}).items()}
    except Exception:  # noqa: BLE001 - the search never stops for the regista
        return soglie.PROCESSI
    spill = raw.get("sulla_cpu", "").strip().lower() in ("1", "true", "si", "sì")
    if spill or (raw.get("modello") and raw["modello"] in soglie.SPILL_MODELLI):
        return soglie.PROCESSI_CEDUTI
    return soglie.PROCESSI


def _skip(row: RicercaFamiglia | None, f: spazio.Famiglia, oggi: date) -> bool:
    if row is None:
        return False
    if row.ultima_notte == oggi:
        return True  # stored tonight already
    if row.verdetto == NON_FUNZIONA and row.verdetto_at is not None:
        recent = row.verdetto_at.astimezone(soglie.ROMA).date() > oggi - timedelta(
            days=soglie.SALTA_NON_FUNZIONA_GIORNI)
        return recent and sorted(row.simboli or []) == list(f.simboli)
    return False


async def pianifica(session: AsyncSession, oggi: date, avvisi: list[str] | None = None) -> list[spazio.Famiglia]:
    """The night's families in order; `avvisi` gets a line when no new combination is planned (nor done tonight)."""
    rows = {r.chiave: r for r in await session.scalars(select(RicercaFamiglia))}
    in_test = set(await session.scalars(select(RicercaCandidata.famiglia).where(RicercaCandidata.stato.in_(VIVE))))
    mp = spazio.famiglie_messa_a_punto(await approved_strategies(session))
    suggested = []
    for r in rows.values():
        if r.suggerita_da is not None and r.ultima_notte is None:
            try:
                suggested.append(spazio.famiglia_suggerita({**(r.ricetta or {}), "simboli": r.simboli},
                                                           r.valuta or ""))
            except (SMTError, KeyError):
                log.warning("suggested family %s not valid any more", r.chiave)
    saltati: list[str] = []
    nuove = spazio.famiglie_nuove(await dati_mod.panieri(session, oggi, saltati))

    def order(fams: list[spazio.Famiglia]) -> list[spazio.Famiglia]:
        def key(f: spazio.Famiglia):
            r = rows.get(f.chiave)
            last = r.ultima_notte if r is not None else None
            return (last is not None, last or date.min)
        return sorted((f for f in fams if f.chiave not in in_test and not _skip(rows.get(f.chiave), f, oggi)),
                      key=key)

    seen: set[str] = set()
    out = []
    for f in order(mp) + order(suggested) + order(nuove):
        if f.chiave not in seen:
            seen.add(f.chiave)
            out.append(f)
    if avvisi is not None and not any(f.tipo == "nuova" for f in out) and not any(
            r.tipo == "nuova" and r.ultima_notte == oggi for r in rows.values()):
        why = (f"le {len(nuove)} combinazioni possibili sono già state scartate negli ultimi "
               f"{soglie.SALTA_NON_FUNZIONA_GIORNI} giorni o sono già candidate" if nuove
               else "nessun portafoglio utilizzabile" + (f" ({'; '.join(saltati)})" if saltati else ""))
        avvisi.append(f"nessuna strategia nuova in programma: {why}")
    return out


@dataclass(frozen=True)
class Attiva:
    """A strategy a candidate must not duplicate: its ref, rules and positions per symbol."""
    ref: str
    strategia: str
    params: dict
    posizioni: dict[str, list[int]]
    famiglia: str | None = None  # a live candidate's family (never a duplicate of its own family)


def posizioni_di(strategia: str, params: dict, barre: dict[str, list[Bar]]) -> dict[str, list[int]]:
    out = {}
    for s, b in barre.items():
        if b:
            try:
                out[s] = valuta.posizioni(strategia, params, b)[-soglie.CORR_BARRE:]
            except SMTError:
                continue
    return out


def _descrizione(f: spazio.Famiglia, params: dict) -> str:
    if f.strategia == combinata.TYPE:
        return combinata.descrivi(strategies.validate_params(combinata.TYPE, params))
    if f.genitore_params is not None:
        return (f"Messa a punto di {f.genitore_ref} ({f.strategia}): "
                f"{spazio.differenze(f.strategia, f.genitore_params, params)}")
    return f"{f.strategia}: {spazio.differenze(f.strategia, f.base, params)}"


async def salva(session: AsyncSession, notte: date, f: spazio.Famiglia, esito: valuta.Esito,
                barre: dict[str, list[Bar]], attive: list[Attiva], now: datetime | None = None
                ) -> RicercaCandidata | None:
    """Store one evaluated family (the caller commits); the candidate, if one was created."""
    now = now or datetime.now(UTC)
    row = await session.get(RicercaFamiglia, f.chiave)
    if row is None:
        row = RicercaFamiglia(chiave=f.chiave, tipo=f.tipo, strategia=f.strategia, nome=f.nome[:300],
                              ricetta=to_jsonable(f.ricetta), simboli=list(f.simboli), valuta=f.valuta,
                              portafoglio_id=f.portafoglio_id, genitore_ref=f.genitore_ref,
                              prove_totali=0, somma_sharpe=0.0, somma_sharpe2=0.0)
        session.add(row)
        await session.flush()
    row.simboli = list(f.simboli)
    row.prove_totali = (row.prove_totali or 0) + esito.n
    row.somma_sharpe = (row.somma_sharpe or 0.0) + esito.somma
    row.somma_sharpe2 = (row.somma_sharpe2 or 0.0) + esito.somma2
    row.ultima_notte = notte
    row.verdetto_at = now
    for p in esito.prove:
        session.add(RicercaProva(notte=notte, famiglia=f.chiave, passo=p["passo"],
                                 params=to_jsonable(p["params"]), metriche=to_jsonable(p["metriche"])))
    if esito.insufficiente:
        row.verdetto, row.motivo = INSUFFICIENTE, esito.motivo
        return None
    if esito.candidato is None:
        row.verdetto, row.motivo = NON_FUNZIONA, esito.motivo
        return None
    params = esito.candidato["params"]
    mine = posizioni_di(f.strategia, params, barre)
    for a in attive:
        if a.ref == f.genitore_ref or a.famiglia == f.chiave:
            continue  # a tuning is meant to resemble its parent; a family's own candidate is not a duplicate
        c = valuta.massima_correlazione(mine, a.posizioni)
        if c >= soglie.MAX_CORRELAZIONE:
            row.verdetto = NON_FUNZIONA
            row.motivo = f"doppione di {a.ref} (correlazione {c:.2f})".replace(".", ",")
            return None
    valuta_cand = f.valuta or (await session.scalar(
        select(Instrument.currency).where(Instrument.symbol == f.simboli[0])) if f.simboli else "") or ""
    cand = RicercaCandidata(
        ref=await nuova_ref(session), famiglia=f.chiave, notte=notte,
        nome=spazio.nome_candidata(f, params)[:300], descrizione=_descrizione(f, params),
        strategia=f.strategia, params=to_jsonable(params), simboli=list(f.simboli), valuta=valuta_cand,
        genitore_ref=f.genitore_ref, origine_id=f.portafoglio_id,
        metriche=to_jsonable({k: v for k, v in esito.candidato.items() if k != "params"}),
        controlli=to_jsonable(esito.controlli), dsr=float(esito.candidato["dsr"]), stato=IN_ATTESA,
        in_attesa_dal=now)
    session.add(cand)
    row.verdetto, row.motivo = CANDIDATA, f"candidata {cand.ref}"
    await session.flush()
    return cand


async def segna_errore(session: AsyncSession, notte: date, f: spazio.Famiglia, motivo: str, now: datetime) -> None:
    """A family whose results could not be stored: «insufficiente» with the error, tried again another night."""
    row = await session.get(RicercaFamiglia, f.chiave)
    if row is None:
        row = RicercaFamiglia(chiave=f.chiave, tipo=f.tipo, strategia=f.strategia, nome=f.nome[:300], ricetta={},
                              simboli=list(f.simboli), valuta=f.valuta, prove_totali=0, somma_sharpe=0.0,
                              somma_sharpe2=0.0)
        session.add(row)
    row.verdetto, row.motivo, row.verdetto_at, row.ultima_notte = INSUFFICIENTE, motivo, now, notte


async def pota(session: AsyncSession, oggi: date) -> int:
    res = await session.execute(delete(RicercaProva).where(
        RicercaProva.notte < oggi - timedelta(days=soglie.PRUNE_GIORNI)))
    return res.rowcount or 0


async def attive(session: AsyncSession, oggi: date, cache: dict[str, list[Bar]]) -> list[Attiva]:
    """The approved daily built-in strategies and the live candidates, with their positions."""
    wanted: list[tuple[str, str, dict, list[str]]] = []
    for a in await approved_strategies(session):
        if (a.type in strategies.STRATEGIES and a.type != "lab" and a.timeframe == "1d" and a.params is not None
                and a.symbols):
            try:
                p = strategies.validate_params(a.type, {k: v for k, v in a.params.items()
                                                        if k not in EXECUTION_KEYS})
            except SMTError:
                continue
            wanted.append((a.ref, a.type, p, list(a.symbols)))
    families: dict[str, str] = {}
    for c in await session.scalars(select(RicercaCandidata).where(RicercaCandidata.stato.in_(VIVE))):
        try:
            wanted.append((c.ref, c.strategia, strategies.validate_params(c.strategia, c.params), list(c.simboli)))
            families[c.ref] = c.famiglia
        except SMTError:
            continue
    need = sorted({s for *_, syms in wanted for s in syms if s not in cache})
    if need:
        cache.update(await dati_mod.barre(session, need, oggi))
    return [Attiva(ref, t, p, posizioni_di(t, p, {s: cache.get(s, []) for s in syms}), families.get(ref))
            for ref, t, p, syms in wanted]


class PoolEsecutore:
    """The process pool (spawn: no state inherited from the event loop's process)."""

    def __init__(self, n: int = soglie.PROCESSI) -> None:
        self._pool = multiprocessing.get_context("spawn").Pool(n)

    def submit(self, fn: Callable, *args: Any) -> Any:
        return self._pool.apply_async(fn, args)

    def pronto(self, handle: Any) -> bool:
        return handle.ready()

    def risultato(self, handle: Any) -> Any:
        return handle.get()

    def termina(self) -> None:
        self._pool.terminate()
        self._pool.join()


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Notte:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 esecutore: Any = None, clock: Callable[[], datetime] = _utcnow, poll_s: float = POLL_S) -> None:
        self._sm, self._redis, self._ex, self._clock, self._poll = sessionmaker, redis, esecutore, clock, poll_s
        self._cache: dict[str, list[Bar]] = {}

    async def esegui(self) -> RicercaNotte | None:
        now = self._clock()
        if not soglie.in_finestra(now):
            return None
        oggi, end = soglie.notte_di(now), soglie.fine_finestra(now)
        async with self._sm() as s:
            row = await s.get(RicercaNotte, oggi)
            if row is not None and row.stato != "in_corso":
                return row
            if row is None:
                s.add(RicercaNotte(notte=oggi, inizio=now, stato="in_corso", avvisi=[]))
            pruned = await pota(s, oggi)
            await s.commit()
            avvisi: list[str] = []
            queue = await pianifica(s, oggi, avvisi)
            if avvisi:
                log.warning("ricerca notturna %s: %s", oggi, "; ".join(avvisi))
                row = await s.get(RicercaNotte, oggi)
                row.avvisi = list(dict.fromkeys([*(row.avvisi or []), *avvisi]))
                await s.commit()
            active = await attive(s, oggi, self._cache)
        log.info("ricerca notturna %s: %d families planned, %d tries pruned", oggi, len(queue), pruned)
        ex = self._ex or PoolEsecutore()
        inflight: list[tuple[Any, spazio.Famiglia, valuta.Dati]] = []
        interrupted, limit = False, soglie.PROCESSI
        try:
            while queue or inflight:
                if self._clock() >= end:
                    interrupted = True
                    break
                limit = await processi(self._redis)
                while queue and len(inflight) < limit:
                    f = queue.pop(0)
                    async with self._sm() as s:
                        d, warnings = await dati_mod.carica(s, list(f.simboli), f.portafoglio_id, oggi,
                                                            cache=self._cache)
                        fam = await s.get(RicercaFamiglia, f.chiave)
                    if warnings:
                        log.info("ricerca %s: %s", f.chiave, "; ".join(warnings))
                    prec = valuta.Precedenti(fam.prove_totali, fam.somma_sharpe, fam.somma_sharpe2) \
                        if fam is not None else valuta.Precedenti(0, 0.0, 0.0)
                    inflight.append((ex.submit(valuta.valuta_famiglia, f, d, prec), f, d))
                done = [item for item in inflight if ex.pronto(item[0])]
                for item in done:
                    inflight.remove(item)
                    h, f, d = item
                    await self._store(oggi, f, d, ex, h, active)
                if not done:
                    await asyncio.sleep(self._poll)
        finally:
            if interrupted or self._ex is None:  # nothing left to wait for: the pool's processes go
                ex.termina()
        async with self._sm() as s:
            row = await s.get(RicercaNotte, oggi)
            row.stato = "interrotta" if interrupted else "completata"
            row.fine = self._clock()
            row.secondi = max(int((row.fine - row.inizio).total_seconds()), 0)
            row.processi = limit
            if row.candidate > soglie.TROPPE_CANDIDATE:
                row.avvisi = [*(row.avvisi or []),
                              f"controlli forse troppo larghi: {row.candidate} candidate in una notte"]
            await s.commit()
        log.info("ricerca notturna %s %s: %d families, %d tries, %d candidates", oggi, row.stato, row.famiglie,
                 row.combinazioni, row.candidate)
        return row

    async def _store(self, oggi: date, f: spazio.Famiglia, d: valuta.Dati, ex: Any, h: Any,
                     active: list[Attiva]) -> None:
        try:
            esito = ex.risultato(h)
        except Exception as e:
            log.exception("ricerca %s failed", f.chiave)
            esito = valuta.Esito(chiave=f.chiave, insufficiente=True, motivo=f"errore: {e}"[:300])
        try:
            async with self._sm() as s:
                cand = await salva(s, oggi, f, esito, d.barre, active, now=self._clock())
                await s.flush()
                await s.commit()
        except Exception as e:
            log.exception("ricerca %s not stored", f.chiave)
            cand = None
            esito = valuta.Esito(chiave=f.chiave, insufficiente=True, combinazioni=esito.combinazioni)
            async with self._sm() as s:
                await segna_errore(s, oggi, f, f"errore nel salvataggio: {e}"[:300], self._clock())
                await s.commit()
        async with self._sm() as s:
            row = await s.get(RicercaNotte, oggi)
            row.famiglie += 1
            row.combinazioni += esito.combinazioni
            if cand is not None:
                row.candidate += 1
                active.append(Attiva(cand.ref, cand.strategia, esito.candidato["params"],
                                     posizioni_di(cand.strategia, esito.candidato["params"], d.barre), f.chiave))
            elif not esito.insufficiente:
                row.scartate += 1
            await s.commit()


class RicercaNotturna:
    """The container's loop: the night's search inside the window, a nap outside."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *, nap_s: float = 60) -> None:
        self._sm, self._redis, self._nap = sessionmaker, redis, nap_s

    async def run(self) -> None:
        while True:
            try:
                await Notte(self._sm, self._redis).esegui()
            except Exception:
                log.exception("ricerca notturna: night failed")
            await asyncio.sleep(self._nap)
