"""The worker job «notizie modello locale» (behind the startup gate): every CHECK_S (the tick's time included; at
least MIN_PAUSE_S of pause), when the master switch is on
(the `local_llm` connector's `enabled`; off: nothing at all, no call to the PC):

1. llama-swap's `/running` (reachable? model loaded or asleep?) → the connector's health and the state;
2. `classificazione` on, a round due (ROUND_S after the last one: the spec's 15 minutes) and the model reachable →
   a round of the new news (`classify.classify_batch`, at most ROUND_MAX); while the model does not answer the
   round stays due and runs as soon as it answers again; so does a round whose turn on the card was given up
   (`newsllm.regista`: the bench holds the card, or another model kept it past the news' limit): next minute;
3. `sentinella` on → after each round, the alerts on the real-money holdings and watch (`alerts.sentinel_alerts`);
4. Rome time in [BACKFILL_FROM, BACKFILL_TO) and the model answering, one batch of BACKFILL_BATCH per tick (about 13
   news a minute at 4–5 s each): `recupero` on and past news never read → a backfill batch
   (newest first); else `ripasso` on (off by default) → a batch of the archive read again by the current version
   (`classify` mode ripasso: the news whose current reading is of an older prompt or model). Resumable by
   construction (the rows of the current version are the progress). Its rows never alert.

The state (`settings.STATE_KEY`): `modello` {raggiungibile, caricato, controllato_at}, `last_round_at`,
`ultimo_giro` {at, classificate, errori, secondi_medi, esito}, `ultima_risposta`, `ripasso` {notte, classificate,
errori, ultimo_at, finito}, `unreachable_since` (since when the
model does not answer: the system sentinel's «sentinella cieca»; cleared by a batch that went through, an empty one
included, or by a reachable probe when the last batch did not fail), `round_failed`, `ultimo_errore`, `avvisi` {giorno, inviati}, `recupero` {notte, classificate,
errori, ultimo_at, finito}, `version`. Times ISO in UTC.

A PC switched off costs one connection attempt of at most CONNECT_TIMEOUT_S per tick; nothing raises out of `run`,
nothing is logged above INFO for an unreachable model (the system sentinel counts the ERROR records)."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from statistics import mean
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.connectors.service import record_health
from smtrading.datasources import gateway
from smtrading.newsllm import serale, settings
from smtrading.newsllm.alerts import sentinel_alerts
from smtrading.newsllm.classify import BatchResult, classify_batch
from smtrading.newsllm.client import LocalLlm
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CHECK_S = 60
MIN_PAUSE_S = 5  # between two ticks, however long the first one was
ROUND_S = 15 * 60
ROUND_MAX = 60
BACKFILL_BATCH = 15
BACKFILL_FROM, BACKFILL_TO = time(0, 30), time(6, 30)
ROME = ZoneInfo("Europe/Rome")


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


def in_backfill_window(now: datetime) -> bool:
    t = now.astimezone(ROME).time()
    return BACKFILL_FROM <= t < BACKFILL_TO


class NewsLlmJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._check_s = check_s

    async def run(self) -> None:
        while True:
            start = monotonic()
            await self.safe_tick()
            await job_tick()
            # the tick's own time counts: a 65 s batch of the night is not followed by a whole idle minute
            await asyncio.sleep(max(min(MIN_PAUSE_S, self._check_s), self._check_s - (monotonic() - start)))

    async def safe_tick(self) -> dict[str, Any] | None:
        try:
            return await self.tick()
        except Exception:
            log.warning("local model job: tick failed", exc_info=True)
            return None

    async def _probe(self, now: datetime) -> dict[str, Any] | None:
        """llama-swap's /running; None when the connector is off."""
        async with self._sm() as s:
            try:
                prep = await settings.prepare(s, "classificazione")
            except SMTError:
                return None
        async with gateway.client_factory() as http:
            src = gateway.build(LocalLlm, prep.config, http)
            out = await src.running()  # type: ignore[attr-defined]
        async with self._sm() as s:
            for other, (ok, error) in src.other_outcomes.items():  # the bus refused the key: «Connettori»
                await record_health(s, other, ok, error)
            await record_health(s, settings.CONNECTOR, bool(out["raggiungibile"]), out.get("errore"))
            await s.commit()
        return {**out, "controllato_at": _iso(now)}

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            sw = await settings.load_switches(s)
            state = await settings.load_state(s)
        await self._evening(now, sw)
        if not sw[settings.MASTER]:
            if state.get("unreachable_since"):  # switched off: not «blind», nothing to tell
                state["unreachable_since"] = None
                async with self._sm() as s:
                    await settings.save_state(s, state)
                    await s.commit()
            return None
        probe = await self._probe(now)
        if probe is None:
            return None
        state["modello"] = probe
        reachable = bool(probe["raggiungibile"])
        if not reachable:
            state["unreachable_since"] = state.get("unreachable_since") or _iso(now)
            state["ultimo_errore"] = probe.get("errore")
        elif not state.get("round_failed"):
            state["unreachable_since"] = None
        result: dict[str, Any] = {}
        last = _ts(state.get("last_round_at"))
        if sw["classificazione"] and reachable and (last is None or now - last >= timedelta(seconds=ROUND_S)):
            res = await classify_batch(self._sm, self._redis, mode="giro", now=now, limit=ROUND_MAX)
            self._after(state, res, now)
            state["last_round_at"] = _iso(now)
            state["ultimo_giro"] = {"at": _iso(now), "classificate": res.classified, "errori": res.errors,
                                    "secondi_medi": round(mean(res.seconds), 2) if res.seconds else None,
                                    "esito": ("modello non raggiungibile: " + (res.error or "")) if res.unreachable
                                    else (res.error or "ok")}
            result["giro"] = res.classified
            if res.occupata:  # the card was busy (the bench, another model): the round stays due, next minute
                state["last_round_at"] = _iso(last) if last else None
            if sw["sentinella"]:
                async with self._sm() as s:
                    told = await sentinel_alerts(s, self._redis, res.rows, now=now)
                    await s.commit()
                day = now.astimezone(ROME).date().isoformat()
                prev = state.get("avvisi") if isinstance(state.get("avvisi"), dict) else {}
                inviati = (prev.get("inviati", 0) if prev.get("giorno") == day else 0) + told["avvisi"]
                state["avvisi"] = {"giorno": day, "inviati": inviati}
        if reachable and in_backfill_window(now) and (sw["recupero"] or sw["ripasso"]):
            # a failed batch is retried next minute; the arrears first, then the ripasso
            res = None
            if sw["recupero"]:
                res = await classify_batch(self._sm, self._redis, mode="recupero", now=now, limit=BACKFILL_BATCH)
                self._after(state, res, now)
                self._night(state, "recupero", res, now)
                result["recupero"] = res.classified
            arrears_done = res is None or (not res.unreachable and res.error is None
                                           and res.classified + res.errors == 0)
            if sw["ripasso"] and arrears_done:
                rip = await classify_batch(self._sm, self._redis, mode="ripasso", now=now, limit=BACKFILL_BATCH)
                self._after(state, rip, now)
                self._night(state, "ripasso", rip, now)
                result["ripasso"] = rip.classified
        async with self._sm() as s:
            await settings.save_state(s, state)
            await s.commit()
        return result

    async def _evening(self, now: datetime, sw: dict[str, bool]) -> None:
        """E10: the evening message of the grave news on titles not ours (`serale`; the master switch not needed)."""
        try:
            async with self._sm() as s:
                if await serale.send(s, self._redis, now, on=sw.get(serale.SWITCH, False)):
                    log.info("evening news: message queued")
                await s.commit()
        except Exception:  # never stops the model's work
            log.warning("evening news: not sent", exc_info=True)

    @staticmethod
    def _night(state: dict[str, Any], key: str, res: BatchResult, now: datetime) -> None:
        """The night's counts of the backfill (`recupero`) or the ripasso in the state."""
        night = now.astimezone(ROME).date().isoformat()
        prev = state.get(key) if isinstance(state.get(key), dict) else {}
        if prev.get("notte") != night:
            prev = {"notte": night, "classificate": 0, "errori": 0}
        prev["classificate"] = prev.get("classificate", 0) + res.classified
        prev["errori"] = prev.get("errori", 0) + res.errors
        prev["ultimo_at"] = _iso(now)
        prev["finito"] = not res.unreachable and res.error is None and (res.classified + res.errors
                                                                         < BACKFILL_BATCH)
        state[key] = prev

    @staticmethod
    def _after(state: dict[str, Any], res: BatchResult, now: datetime) -> None:
        if res.version:
            state["version"] = res.version
        if res.classified or res.errors:
            state["ultima_risposta"] = _iso(now)
        if res.unreachable:
            state["round_failed"] = True
            state["unreachable_since"] = state.get("unreachable_since") or _iso(now)
            state["ultimo_errore"] = res.error
        elif res.error is None:  # the batch went through (an empty queue included): the failure is over
            state["round_failed"] = False
            state["unreachable_since"] = None
