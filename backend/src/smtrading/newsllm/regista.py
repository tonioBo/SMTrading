"""The «regista della scheda» (owner's request of 11/12, spec 2026-12-12-regista-scheda-design): ONE queue of every
SMTrading request to the home PC's GPU, shared by all SMTrading processes (worker, api, the bench's CLI) through Redis,
so that two processes never ask llama-swap for different models at the same time and a model is changed only when it
is worth it. llama-swap holds one model at a time: a request for another model unloads the current one and loads the
new one (1.4–45 s), so different jobs with different models (`newsllm.settings` «modelli») would thrash the card.

Every request (`turno`) declares its job (`LAVORI`: its priority class, `CLASSI`) and its model. `LocalLlm.chat_timed`
and the transcription client (`conferencecall.asr`) take a turn around their HTTP call: no caller goes around them.

Priority classes (rank 0 = most important; owner: notizie gravi > notizie > chat > documenti/call > riassunti/podcast/
ripasso), each with
- `attesa_max_s`: after waiting this long a request makes a switch to its model due (once the running requests end);
- `rinuncia_s`: after waiting this long it gives up (`Rinuncia`, which the client turns into `GpuOccupata`, an
  `LlmUnavailable`: the job's existing error path — the round ends, the news stay in the queue).

    class          rank  max wait  give up   jobs
    notizie_gravi   0     45 s     150 s    classificazione (the round of the new news: it finds the grave ones and
                                             feeds the sentinel of the real-money holdings)
    notizie         1     90 s     180 s    fonti_eu (the European sources' translation)
    chat            2     20 s      90 s    chat (a person waits on the screen; no caller yet)
    documenti       3    10 min    15 min   documenti, conference_call, prima_dei_conti, umore, banche_centrali,
                                             dati_macro, legami, voci
    fondo           4    30 min    40 min   riassunti, recupero, ripasso, altro (a request without a job);
                                             podcast: 3 min / 8 min (it has a broadcast time) and waits for the bench;
                                             voce_podcast the same (the voice B on the whole card, podcast.scheda)

Why these numbers: the news must be at most ~2–3 minutes late. A news request waits at most 45 s before forcing a
switch, then the running requests of the other model end (a lower-class request is short: one answer, ~5–60 s) and the
new model loads (≤45 s): ~2.5 min in the worst case, and the 150 s give-up keeps the round from piling up (the round
stays due and is tried again the next minute). Documents and calls are read in the background: 10 minutes of patience
spare a swap in a busy hour. Digests, podcast and the night's work give way to everything (30 min), the podcast less
(its edition has a time; after its deadline it goes out with the templates, as when the model is off).

Rules of the decision (`decidi`, pure; run under a short Redis mutex by whichever waiting process polls first):
1. The bench («banco di prova», `banco_esclusivo`) holds the card: nothing is granted. Jobs without `aspetta_banco`
   give up at once («salta il giro»: the classification retries next minute, never piling up); the podcast and the chat
   wait up to their deadline.
2. Nothing loaded (or the loaded model unloaded by llama-swap after its 10-minute ttl, SCARICATO_DOPO_S): the most
   important waiting request picks the model; every waiting request for that model goes together (batching). A load
   is not a switch.
3. Requests for the loaded model are granted together (batching) — except those HELD: a waiting request of another
   model with a better rank holds the loaded model's lower-ranked requests (after the dwell), so the more important job
   gets the card as soon as the running requests end.
4. A switch to another model is due when (first match):
   - «scheda libera»: nothing for the loaded model waits or runs for IDLE_GRACE_S (a job's next request comes within a
     second: the grace keeps a sequential job's batch together);
   - and only MIN_DWELL_S after the last switch (each swap buys at least as much work as it costs):
     «attesa massima» a request waited its class's max wait; «coda piena» CODA_PIENA requests wait for one model;
     «priorità» the best waiting request outranks everything the loaded model has waiting or running.
   The chosen request is the overdue one first, then the best rank, then the oldest. While a switch is due nothing
   new is granted to the loaded model; when its running requests end the switch happens and every waiting request for
   the new model is granted.

Redis (keys `regista:*`): BIGLIETTI hash id → ticket JSON (stato «attesa» | «corsa»), each with its heartbeat key
VIVO<id> (TTL TICKET_TTL_S, refreshed every HEARTBEAT_S while waiting and running: a crashed process's ticket expires
and is purged); SCHEDA hash {modello, dal (the last switch or load), ultima_attivita}; MUTEX (SET NX PX); BANCO_KEY the
bench's exclusive lease (TTL BANCO_TTL_S, refreshed); CAMBI the last CAMBI_MAX switches {at, da, a, perche, lavoro};
CAMBI_GIORNO<YYYY-MM-DD> (Rome) the switches of the day. `stato` is the snapshot for «Elaborazioni GPU» («Regista»).

Waits are async (`asyncio.sleep(POLL_S)`), never blocking the event loop; a waiting worker job reports `job_tick` so
it is not taken for frozen. Redis unavailable (any error of the protocol): fail open — the request goes straight to
the PC as before, with a warning (at most once a minute); the trading never waits for the GPU's queue. Without a Redis
client (unit tests, the bench's own requests that already hold the exclusive lease) a turn is a no-op."""

import asyncio
import contextlib
import json
import logging
import os
import socket
import sys
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from smtrading.flow import pulses
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")

BIGLIETTI = "regista:biglietti"
VIVO = "regista:vivo:"
SCHEDA = "regista:scheda"
MUTEX = "regista:mutex"
BANCO_KEY = "regista:banco"
CAMBI = "regista:cambi"
CAMBI_GIORNO = "regista:cambi:"

ATTESA = "attesa"
CORSA = "corsa"
ALTRO = "altro"
BANCO = "banco"  # the bench's own requests: they pass, the bench holds the exclusive lease

MIN_DWELL_S = 60.0
IDLE_GRACE_S = 5.0
CODA_PIENA = 3
SCARICATO_DOPO_S = 600.0  # llama-swap's ttl (tools/windows/llm/config.yaml)
POLL_S = 0.5
TICKET_TTL_S = 20
HEARTBEAT_S = 5.0
MUTEX_TTL_MS = 2000
BANCO_TTL_S = 60
BANCO_SVUOTA_S = 300.0  # the bench waits at most this long for the running requests to end
CAMBI_MAX = 50
CAMBI_GIORNO_TTL_S = 8 * 86400
JOB_TICK_S = 15.0
WARN_EVERY_S = 60.0


@dataclass(frozen=True)
class Classe:
    rango: int
    attesa_max_s: float
    rinuncia_s: float
    etichetta: str


CLASSI: dict[str, Classe] = {
    "notizie_gravi": Classe(0, 45, 150, "notizie gravi"),
    "notizie": Classe(1, 90, 180, "notizie"),
    "chat": Classe(2, 20, 90, "chat"),
    "documenti": Classe(3, 600, 900, "documenti e call"),
    "fondo": Classe(4, 1800, 2400, "riassunti, podcast, ripasso"),
}


@dataclass(frozen=True)
class Lavoro:
    classe: str
    etichetta: str
    attesa_max_s: float | None = None  # None: the class's
    rinuncia_s: float | None = None
    aspetta_banco: bool = False  # waits while the bench runs (else gives up at once)


LAVORI: dict[str, Lavoro] = {
    "classificazione": Lavoro("notizie_gravi", "giro delle notizie"),
    "fonti_eu": Lavoro("notizie", "fonti europee"),
    "chat": Lavoro("chat", "chat", aspetta_banco=True),
    "documenti": Lavoro("documenti", "documenti societari"),
    "conference_call": Lavoro("documenti", "conference call"),
    "prima_dei_conti": Lavoro("documenti", "prima dei conti"),
    "umore": Lavoro("documenti", "umore dei social"),
    # the pieces of information of 16/12 (smtrading.informazioni): read in the background, behind the news
    "banche_centrali": Lavoro("documenti", "banche centrali"),
    "dati_macro": Lavoro("documenti", "dati macro"),
    "legami": Lavoro("documenti", "legami tra aziende"),
    "voci": Lavoro("documenti", "voci non confermate"),
    "riassunti": Lavoro("fondo", "riassunti per gli agenti"),
    "podcast": Lavoro("fondo", "podcast", attesa_max_s=180, rinuncia_s=480, aspetta_banco=True),
    # E16 voce B (smtrading.podcast.scheda): VoxCPM2 holds the whole card for one episode (~5 min), behind the news;
    # its deadline (`scadenza`) leaves room for Kokoro before the edition's limit
    "voce_podcast": Lavoro("fondo", "voce del podcast", attesa_max_s=180, rinuncia_s=480, aspetta_banco=True),
    "recupero": Lavoro("fondo", "recupero notturno"),
    "ripasso": Lavoro("fondo", "ripasso dell'archivio"),
    ALTRO: Lavoro("fondo", "altro"),
}


def lavoro_di(lavoro: str) -> Lavoro:
    return LAVORI.get(lavoro) or LAVORI[ALTRO]


def attesa_max(lavoro: str) -> float:
    spec = lavoro_di(lavoro)
    return spec.attesa_max_s if spec.attesa_max_s is not None else CLASSI[spec.classe].attesa_max_s


def rinuncia(lavoro: str) -> float:
    spec = lavoro_di(lavoro)
    return spec.rinuncia_s if spec.rinuncia_s is not None else CLASSI[spec.classe].rinuncia_s


class Rinuncia(Exception):
    """A request gave up its turn (waited past its limit, or the bench holds the card): plain Italian."""


class BancoOccupato(Exception):
    """Another bench already holds the card."""


def _clock() -> float:
    return time.time()


# --- the decision ---------------------------------------------------------------------------------------------------
@dataclass
class Biglietto:
    id: str
    lavoro: str
    rango: int
    modello: str
    dal: float
    attesa_max: float
    stato: str = ATTESA
    concesso_at: float | None = None
    chi: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def of(cls, raw: Any) -> "Biglietto | None":
        try:
            d = json.loads(raw)
            return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})
        except (ValueError, TypeError, KeyError):
            return None


@dataclass
class Scheda:
    modello: str | None
    dal: float | None
    ultima_attivita: float | None


@dataclass
class Decisione:
    concessi: list[str] = field(default_factory=list)
    trattenuti: list[str] = field(default_factory=list)
    modello: str | None = None  # the model now loaded, when it changes (a load or a switch)
    cambio: dict[str, Any] | None = None  # a switch {da, a, perche, lavoro}; None for a mere load


def _order(x: Biglietto) -> tuple[int, float]:
    return x.rango, x.dal


def decidi(biglietti: list[Biglietto], scheda: Scheda, now: float, *, banco: bool = False) -> Decisione:
    """Which waiting tickets go now (the module's rules)."""
    attesa = sorted((x for x in biglietti if x.stato == ATTESA), key=_order)
    corsa = [x for x in biglietti if x.stato == CORSA]
    if banco or not attesa:
        return Decisione()
    current = scheda.modello
    if corsa and current not in {x.modello for x in corsa}:  # the state was lost: trust what runs
        current = corsa[0].modello
    last = scheda.ultima_attivita
    unloaded = current is not None and not corsa and (last is None or now - last >= SCARICATO_DOPO_S)
    if current is None or unloaded:
        model = attesa[0].modello
        return Decisione(concessi=[x.id for x in attesa if x.modello == model], modello=model)
    stessi = [x for x in attesa if x.modello == current]
    altri = [x for x in attesa if x.modello != current]
    if not altri:
        return Decisione(concessi=[x.id for x in stessi])
    dwell_ok = scheda.dal is None or now - scheda.dal >= MIN_DWELL_S
    idle = not stessi and not corsa and (last is None or now - last >= IDLE_GRACE_S)
    target: Biglietto | None = None
    why = ""
    if idle:
        target, why = altri[0], "scheda libera"
    elif dwell_ok:
        overdue = [x for x in altri if now - x.dal >= x.attesa_max]
        per_model = Counter(x.modello for x in altri)
        full = [x for x in altri if per_model[x.modello] >= CODA_PIENA]
        if overdue:
            target, why = overdue[0], "attesa massima"
        elif full:
            target, why = full[0], "coda piena"
        elif stessi + corsa and altri[0].rango < min(x.rango for x in stessi + corsa):
            target, why = altri[0], "priorità"
    if target is None:
        top = altri[0].rango
        held = [x.id for x in stessi if dwell_ok and x.rango > top]
        return Decisione(concessi=[x.id for x in stessi if x.id not in held], trattenuti=held)
    if corsa:  # the switch is due: nothing new for the loaded model, the running requests end first
        return Decisione(trattenuti=[x.id for x in stessi])
    return Decisione(concessi=[x.id for x in attesa if x.modello == target.modello], modello=target.modello,
                     cambio={"da": current, "a": target.modello, "perche": why, "lavoro": target.lavoro})


# --- Redis ------------------------------------------------------------------------------------------------------------
_last_warning = 0.0


def _fail_open(what: str) -> None:
    """Called in an `except` block: one warning a minute at most, with the error."""
    global _last_warning
    now = time.monotonic()
    if now - _last_warning >= WARN_EVERY_S:
        _last_warning = now
        log.warning("regista della scheda: Redis not usable (%s), fail open: the request goes straight", what,
                    exc_info=sys.exc_info()[1])


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


def _f(v: Any) -> float | None:
    try:
        return float(_s(v)) if v is not None else None
    except ValueError:
        return None


def _iso(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, UTC).isoformat() if t else None


def _giorno(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).astimezone(ROME).date().isoformat()


async def _scheda(redis: Any) -> Scheda:
    raw = {_s(k): v for k, v in (await redis.hgetall(SCHEDA) or {}).items()}
    model = _s(raw["modello"]) if raw.get("modello") not in (None, b"", "") else None
    return Scheda(model, _f(raw.get("dal")), _f(raw.get("ultima_attivita")))


async def _biglietti(redis: Any, *, purge: bool) -> list[Biglietto]:
    raw = await redis.hgetall(BIGLIETTI) or {}
    tickets = {_s(k): Biglietto.of(v) for k, v in raw.items()}
    ids = list(tickets)
    alive = await redis.mget([VIVO + i for i in ids]) if ids else []
    dead = [i for i, a in zip(ids, alive, strict=True) if a is None or tickets[i] is None]
    if dead and purge:
        await redis.hdel(BIGLIETTI, *dead)
        log.info("regista della scheda: %d tickets of a stopped process removed", len(dead))
    return [t for i, t in tickets.items() if i not in dead and t is not None]


async def _banco(redis: Any) -> dict[str, Any] | None:
    raw = await redis.get(BANCO_KEY)
    if raw is None:
        return None
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {"chi": "?"}
    except ValueError:
        return {"chi": "?"}


async def _registra_cambio(redis: Any, now: float, cambio: dict[str, Any], *, conta: bool = True) -> None:
    await redis.lpush(CAMBI, json.dumps({"at": _iso(now), **cambio}))
    await redis.ltrim(CAMBI, 0, CAMBI_MAX - 1)
    if conta:
        key = CAMBI_GIORNO + _giorno(now)
        await redis.incr(key)
        await redis.expire(key, CAMBI_GIORNO_TTL_S)
    log.info("regista della scheda: %s → %s (%s, %s)", cambio.get("da"), cambio.get("a"), cambio.get("perche"),
             cambio.get("lavoro"))


async def _decide_and_write(redis: Any) -> None:
    now = _clock()
    tickets = await _biglietti(redis, purge=True)
    d = decidi(tickets, await _scheda(redis), now, banco=await redis.exists(BANCO_KEY) > 0)
    by_id = {t.id: t for t in tickets}
    for i in d.concessi:
        t = by_id[i]
        t.stato, t.concesso_at = CORSA, now
        await redis.hset(BIGLIETTI, i, json.dumps(t.as_dict()))
    if d.modello is not None:
        await redis.hset(SCHEDA, mapping={"modello": d.modello, "dal": now})
    if d.cambio is not None:
        await _registra_cambio(redis, now, d.cambio)
    if d.concessi:
        await redis.hset(SCHEDA, "ultima_attivita", now)


async def _turno(redis: Any, my_id: str) -> str | None:
    """One pass: decide under the mutex when free; my ticket's state (None: gone)."""
    token = uuid.uuid4().hex
    if await redis.set(MUTEX, token, nx=True, px=MUTEX_TTL_MS):
        try:
            await _decide_and_write(redis)
        finally:
            if _s(await redis.get(MUTEX) or b"") == token:
                await redis.delete(MUTEX)
    raw = await redis.hget(BIGLIETTI, my_id)
    t = Biglietto.of(raw) if raw is not None else None
    return t.stato if t else None


async def _attendi(redis: Any, lavoro: str, modello: str, scadenza: float | None) -> str:
    """Waits for the grant; the ticket's id. Rinuncia when the limit passes or the bench skips it."""
    spec = lavoro_di(lavoro)
    now = _clock()
    limit = now + rinuncia(lavoro)
    if scadenza is not None:
        limit = min(limit, scadenza)
    t = Biglietto(id=uuid.uuid4().hex, lavoro=lavoro, rango=CLASSI[spec.classe].rango, modello=modello, dal=now,
                  attesa_max=attesa_max(lavoro), chi=f"{socket.gethostname()}:{os.getpid()}")
    granted = False
    try:
        last_tick = now
        while True:
            await redis.set(VIVO + t.id, "1", ex=TICKET_TTL_S)
            banco = await _banco(redis)
            if banco is not None and not spec.aspetta_banco:
                raise Rinuncia("banco di prova in corso: il lavoro salta questo giro")
            if await redis.hget(BIGLIETTI, t.id) is None:  # new, or purged after a long pause: (back) in line
                await redis.hset(BIGLIETTI, t.id, json.dumps(t.as_dict()))
            if await _turno(redis, t.id) == CORSA:
                granted = True
                return t.id
            now = _clock()
            if now >= limit:
                why = "banco di prova in corso" if banco is not None else "scheda occupata da un altro modello"
                raise Rinuncia(f"{why}: {spec.etichetta} ha aspettato {round(now - t.dal)} s il turno di {modello}")
            if now - last_tick >= JOB_TICK_S:
                last_tick = now
                await job_tick()
            await asyncio.sleep(POLL_S)
    finally:
        if not granted:
            with contextlib.suppress(Exception):
                await redis.hdel(BIGLIETTI, t.id)
                await redis.delete(VIVO + t.id)


async def _battito(redis: Any, key: str, ttl: int, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        with contextlib.suppress(Exception):
            await redis.expire(key, ttl)


async def _esci(redis: Any, my_id: str) -> None:
    await redis.hdel(BIGLIETTI, my_id)
    await redis.delete(VIVO + my_id)
    await redis.hset(SCHEDA, "ultima_attivita", _clock())


async def _conta(redis: Any, lavoro: str, *, ok: bool) -> None:
    """A turn on the «Fiume dei flussi» (`flow.pulses.GPU_TURNO`, per minute and job; never raises)."""
    await pulses.add(redis, pulses.GPU_TURNO, lavoro if lavoro in LAVORI else ALTRO, ok=ok)


@contextlib.asynccontextmanager
async def turno(redis: Any, lavoro: str, modello: str, *, scadenza: float | None = None) -> AsyncIterator[None]:
    """The GPU for one request of `lavoro` on `modello`: waits its turn (async), holds it while the body runs.
    `scadenza`: an epoch time after which the request gives up anyway (the podcast's deadline). Rinuncia when it
    gives up; any Redis failure lets the request go straight (fail open)."""
    if redis is None or lavoro == BANCO:
        yield
        return
    my_id: str | None = None
    try:
        my_id = await _attendi(redis, lavoro, modello, scadenza)
    except Rinuncia as e:
        log.info("regista della scheda: %s", e)
        await _conta(redis, lavoro, ok=False)
        raise
    except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
        _fail_open(f"turno {lavoro}")
    await _conta(redis, lavoro, ok=True)
    if my_id is None:
        yield
        return
    beat = asyncio.create_task(_battito(redis, VIVO + my_id, TICKET_TTL_S, HEARTBEAT_S))
    try:
        yield
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await beat
        try:
            await _esci(redis, my_id)
        except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
            _fail_open(f"fine turno {lavoro}")


async def _in_corso(redis: Any) -> int:
    return sum(1 for t in await _biglietti(redis, purge=False) if t.stato == CORSA)


@contextlib.asynccontextmanager
async def banco_esclusivo(redis: Any, chi: str, *, svuota_s: float = BANCO_SVUOTA_S,
                          poll_s: float = 1.0) -> AsyncIterator[None]:
    """The whole card for the bench (`modelli-valuta`, `newsllm-valuta`): nothing else is granted while it runs; it
    starts when the running requests end (at most `svuota_s`, then it goes on with a warning). BancoOccupato when
    another bench holds it; Redis unavailable: fail open (the bench runs, with a warning)."""
    if redis is None:
        yield
        return
    token = uuid.uuid4().hex
    try:
        ok = await redis.set(BANCO_KEY, json.dumps({"chi": chi, "dal": _clock(), "token": token}), nx=True,
                             ex=BANCO_TTL_S)
    except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
        _fail_open("banco")
        yield
        return
    if not ok:
        other = await _banco(redis) or {}
        raise BancoOccupato(f"un altro banco di prova è in corso ({other.get('chi', '?')}, "
                            f"dalle {_iso(_f(other.get('dal'))) or '?'})")
    beat = asyncio.create_task(_battito(redis, BANCO_KEY, BANCO_TTL_S, BANCO_TTL_S / 4))
    try:
        try:
            t0 = _clock()
            while await _in_corso(redis) and _clock() - t0 < svuota_s:
                await asyncio.sleep(poll_s)
            if await _in_corso(redis):
                log.warning("banco di prova: requests still running after %.0f s, starting anyway", svuota_s)
            await _registra_cambio(redis, _clock(), {"da": (await _scheda(redis)).modello, "a": None,
                                                     "perche": "banco di prova", "lavoro": chi}, conta=False)
        except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
            _fail_open("banco")
        await pulses.add(redis, pulses.GPU_TURNO, BANCO)  # the bench holds the card (the river)
        yield
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await beat
        try:
            mine = await _banco(redis)
            if mine and mine.get("token") == token:
                await redis.delete(BANCO_KEY)
            # the bench left some model loaded: unknown, the next request loads its own (not a switch)
            await redis.hset(SCHEDA, mapping={"modello": "", "dal": _clock(), "ultima_attivita": _clock()})
        except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
            _fail_open("fine banco")


async def stato(redis: Any) -> dict[str, Any]:
    """The «Regista» panel: {attivo, banco {chi, dal} | null, modello, caricato_dal, ultima_attivita, in_corso
    [{lavoro, etichetta, modello, da_s}], in_coda [{lavoro, etichetta, classe, modello, attesa_s, trattenuto?}],
    per_lavoro {lavoro: n waiting}, cambi [{at, da, a, perche, lavoro}] newest first, cambi_oggi}. Never raises
    ({attivo: false} when Redis cannot be read). Reads only."""
    if redis is None:
        return {"attivo": False}
    try:
        now = _clock()
        tickets = await _biglietti(redis, purge=False)
        scheda = await _scheda(redis)
        banco = await _banco(redis)
        cambi = [json.loads(x) for x in await redis.lrange(CAMBI, 0, 9)]
        oggi = await redis.get(CAMBI_GIORNO + _giorno(now))
    except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
        return {"attivo": False}

    def row(t: Biglietto, since: float) -> dict[str, Any]:
        spec = lavoro_di(t.lavoro)
        return {"lavoro": t.lavoro, "etichetta": spec.etichetta, "classe": CLASSI[spec.classe].etichetta,
                "modello": t.modello, since_key(t): round(max(0.0, now - since), 1)}

    def since_key(t: Biglietto) -> str:
        return "da_s" if t.stato == CORSA else "attesa_s"

    waiting = sorted((t for t in tickets if t.stato == ATTESA), key=_order)
    return {
        "attivo": True,
        "banco": {"chi": banco.get("chi"), "dal": _iso(_f(banco.get("dal")))} if banco else None,
        "modello": scheda.modello,
        "caricato_dal": _iso(scheda.dal) if scheda.modello else None,
        "ultima_attivita": _iso(scheda.ultima_attivita),
        "in_corso": [row(t, t.concesso_at or t.dal) for t in tickets if t.stato == CORSA],
        "in_coda": [row(t, t.dal) for t in waiting],
        "per_lavoro": dict(Counter(t.lavoro for t in waiting)),
        "cambi": cambi,
        "cambi_oggi": int(_s(oggi)) if oggi is not None else 0,
    }


@contextlib.asynccontextmanager
async def redis_per_cli() -> AsyncIterator[Any]:
    """A Redis client for a command-line process (the bench, `newsllm-valuta`, `conference-call`), so that it takes
    its turn too; None when it cannot be made (fail open)."""
    try:
        from redis.asyncio import Redis

        from smtrading.common.config import get_settings

        client = Redis.from_url(get_settings().redis_url, socket_connect_timeout=3, socket_timeout=5)
    except Exception:  # noqa: BLE001 - fail open: Redis never blocks a request
        _fail_open("cli")
        yield None
        return
    try:
        yield client
    finally:
        with contextlib.suppress(Exception):
            await client.aclose()
