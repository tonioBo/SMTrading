"""The «regista della scheda» (`newsllm.regista`): the pure decision (priorities, batching, switch rules, hold, dwell,
unloaded model, bench), then the Redis protocol on an in-memory Redis (grants, waits, give-up, bench exclusivity,
crash expiry, fail-open, no event-loop blocking, observability)."""

import asyncio
import fnmatch
import json
import time
from contextlib import suppress

import pytest

from smtrading.newsllm import regista
from smtrading.newsllm.regista import ATTESA, CORSA, Biglietto, Scheda, decidi


# --- an in-memory asyncio Redis: the few commands the regista uses, bytes out, TTLs on the regista's clock ---------
class FakeRedis:
    def __init__(self, clock):
        self.clock = clock
        self.kv: dict[str, object] = {}
        self.exp: dict[str, float] = {}
        self.fail = False

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    def _alive(self, k):
        if k in self.exp and self.exp[k] <= self.clock():
            self.kv.pop(k, None)
            self.exp.pop(k, None)
        return k in self.kv

    @staticmethod
    def _b(v):
        return v if isinstance(v, bytes) else str(v).encode()

    def _ttl(self, k, ex=None, px=None):
        if ex is not None:
            self.exp[k] = self.clock() + ex
        elif px is not None:
            self.exp[k] = self.clock() + px / 1000
        else:
            self.exp.pop(k, None)

    async def set(self, k, v, nx=False, ex=None, px=None):
        self._check()
        if nx and self._alive(k):
            return None
        self.kv[k] = self._b(v)
        self._ttl(k, ex, px)
        return True

    async def get(self, k):
        self._check()
        return self.kv[k] if self._alive(k) and isinstance(self.kv[k], bytes) else None

    async def mget(self, keys):
        self._check()
        return [await self.get(k) for k in keys]

    async def delete(self, *ks):
        self._check()
        n = 0
        for k in ks:
            if self._alive(k):
                n += 1
            self.kv.pop(k, None)
            self.exp.pop(k, None)
        return n

    async def exists(self, *ks):
        self._check()
        return sum(1 for k in ks if self._alive(k))

    async def expire(self, k, secs):
        self._check()
        if self._alive(k):
            self.exp[k] = self.clock() + secs
            return True
        return False

    def _h(self, k):
        if not self._alive(k):
            self.kv[k] = {}
        return self.kv[k]

    async def hset(self, k, key=None, value=None, mapping=None):
        self._check()
        h = self._h(k)
        items = dict(mapping or {})
        if key is not None:
            items[key] = value
        for f, v in items.items():
            h[self._b(f)] = self._b(v)
        return len(items)

    async def hget(self, k, f):
        self._check()
        return self._h(k).get(self._b(f)) if self._alive(k) else None

    async def hgetall(self, k):
        self._check()
        return dict(self.kv[k]) if self._alive(k) else {}

    async def hdel(self, k, *fs):
        self._check()
        h = self._h(k)
        return sum(1 for f in fs if h.pop(self._b(f), None) is not None)

    async def lpush(self, k, *vs):
        self._check()
        lst = self.kv.setdefault(k, [])
        for v in vs:
            lst.insert(0, self._b(v))
        return len(lst)

    async def ltrim(self, k, a, b):
        self._check()
        lst = self.kv.get(k, [])
        self.kv[k] = lst[a:b + 1 if b >= 0 else None]

    async def lrange(self, k, a, b):
        self._check()
        lst = self.kv.get(k, [])
        return lst[a:b + 1 if b >= 0 else None]

    async def incr(self, k):
        self._check()
        v = int(self.kv.get(k, b"0")) + 1 if self._alive(k) else 1
        self.kv[k] = str(v).encode()
        return v

    async def keys(self, pattern):
        return [k.encode() for k in list(self.kv) if self._alive(k) and fnmatch.fnmatch(k, pattern)]


class Clock:
    """Real time plus an offset the test moves forward (a crashed process's lease expiring, a long wait)."""

    def __init__(self):
        self.offset = 0.0

    def __call__(self):
        return time.time() + self.offset


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(regista, "_clock", c)
    monkeypatch.setattr(regista, "POLL_S", 0.01)
    return c


@pytest.fixture
def r(clock):
    return FakeRedis(clock)


# --- the pure decision ----------------------------------------------------------------------------------------------
NOW = 1_000_000.0


def b(i, lavoro, modello, dal=NOW - 1, stato=ATTESA):
    spec = regista.lavoro_di(lavoro)
    return Biglietto(id=i, lavoro=lavoro, rango=regista.CLASSI[spec.classe].rango, modello=modello, dal=dal,
                     attesa_max=regista.attesa_max(lavoro), stato=stato)


def loaded(modello, dal=NOW - 3600, attivita=NOW - 1):
    return Scheda(modello=modello, dal=dal, ultima_attivita=attivita)


def test_nothing_loaded_the_most_important_request_picks_the_model_and_its_batch_goes_together():
    d = decidi([b("p", "podcast", "big", dal=NOW - 50), b("g", "classificazione", "small"),
                b("g2", "fonti_eu", "small"), b("r", "riassunti", "big")], Scheda(None, None, None), NOW)
    assert sorted(d.concessi) == ["g", "g2"]
    assert d.modello == "small" and d.cambio is None  # a first load is not a switch


def test_same_model_requests_are_all_granted_while_nobody_else_waits():
    d = decidi([b("a", "riassunti", "m"), b("c", "podcast", "m"), b("x", "classificazione", "m", stato=CORSA)],
               loaded("m"), NOW)
    assert sorted(d.concessi) == ["a", "c"] and d.cambio is None


def test_another_model_waits_while_the_loaded_one_works_until_its_max_wait():
    other = b("o", "riassunti", "other", dal=NOW - 60)
    d = decidi([other, b("s", "riassunti", "m"), b("x", "riassunti", "m", stato=CORSA)], loaded("m"), NOW)
    assert d.concessi == ["s"] and d.cambio is None and d.modello is None


def test_max_wait_reached_switches_after_the_running_requests_drain():
    other = b("o", "documenti", "other", dal=NOW - regista.attesa_max("documenti") - 1)
    busy = [other, b("s", "riassunti", "m"), b("x", "riassunti", "m", stato=CORSA)]
    d = decidi(busy, loaded("m"), NOW)
    assert d.concessi == [] and d.trattenuti == ["s"]  # nothing new for m: the switch is due
    d = decidi([other, b("s", "riassunti", "m")], loaded("m"), NOW)  # the running one ended
    assert d.concessi == ["o"] and d.modello == "other"
    assert d.cambio == {"da": "m", "a": "other", "perche": "attesa massima", "lavoro": "documenti"}


def test_the_minimum_dwell_protects_a_model_just_loaded():
    other = b("o", "documenti", "other", dal=NOW - 10_000)
    scheda = loaded("m", dal=NOW - regista.MIN_DWELL_S + 5)
    d = decidi([other, b("s", "riassunti", "m"), b("x", "riassunti", "m", stato=CORSA)], scheda, NOW)
    assert d.concessi == ["s"] and d.cambio is None


def test_an_idle_card_goes_to_the_other_model_after_the_grace_only():
    other = b("o", "riassunti", "other")
    d = decidi([other], loaded("m", attivita=NOW - regista.IDLE_GRACE_S / 2), NOW)
    assert d.concessi == [] and d.cambio is None  # the loaded model's job may ask again at once
    d = decidi([other], loaded("m", dal=NOW - 1, attivita=NOW - regista.IDLE_GRACE_S - 0.1), NOW)
    assert d.concessi == ["o"] and d.cambio["perche"] == "scheda libera"  # idle: no dwell needed


def test_a_higher_priority_request_for_another_model_holds_the_loaded_models_lower_ones():
    news = b("n", "classificazione", "small")
    d = decidi([news, b("p", "podcast", "big"), b("x", "podcast", "big", stato=CORSA)], loaded("big"), NOW)
    assert d.concessi == [] and d.trattenuti == ["p"]
    d = decidi([news, b("p", "podcast", "big")], loaded("big"), NOW)
    assert d.concessi == ["n"] and d.cambio["perche"] == "priorità" and d.modello == "small"


def test_the_loaded_models_requests_that_outrank_the_waiting_one_still_go():
    d = decidi([b("d", "documenti", "other"), b("g", "classificazione", "m"), b("r", "riassunti", "m")],
               loaded("m"), NOW)
    assert d.concessi == ["g"] and d.trattenuti == ["r"] and d.cambio is None


def test_a_full_queue_of_another_model_is_worth_a_switch():
    others = [b(f"o{i}", "riassunti", "other") for i in range(regista.CODA_PIENA)]
    d = decidi([*others, b("s", "riassunti", "m")], loaded("m"), NOW)
    assert sorted(d.concessi) == sorted(o.id for o in others) and d.cambio["perche"] == "coda piena"


def test_a_model_llama_swap_already_unloaded_is_no_switch():
    d = decidi([b("o", "riassunti", "other")], loaded("m", attivita=NOW - regista.SCARICATO_DOPO_S - 1), NOW)
    assert d.concessi == ["o"] and d.modello == "other" and d.cambio is None


def test_nothing_is_granted_while_the_bench_holds_the_card():
    assert decidi([b("g", "classificazione", "m")], loaded("m"), NOW, banco=True).concessi == []


def test_every_job_of_the_gpu_settings_has_a_class():
    from smtrading.newsllm import settings

    for job in settings.JOBS:
        assert regista.lavoro_di(job).classe in regista.CLASSI, job
    assert regista.lavoro_di("sconosciuto") == regista.LAVORI[regista.ALTRO]
    ranks = [regista.CLASSI[c].rango for c in ("notizie_gravi", "notizie", "chat", "documenti", "fondo")]
    assert ranks == sorted(ranks) and len(set(ranks)) == 5
    for c in regista.CLASSI.values():
        assert c.attesa_max_s < c.rinuncia_s
    # the news at most ~2–3 minutes late
    assert regista.rinuncia("classificazione") <= 180 and regista.rinuncia("fonti_eu") <= 180


# --- the Redis protocol --------------------------------------------------------------------------------------------
async def test_a_lone_request_goes_at_once_and_leaves_nothing_behind(r):
    async with regista.turno(r, "classificazione", "m"):
        st = await regista.stato(r)
        assert [x["lavoro"] for x in st["in_corso"]] == ["classificazione"] and st["modello"] == "m"
    st = await regista.stato(r)
    assert st["in_corso"] == [] and st["in_coda"] == [] and st["modello"] == "m"


async def test_no_redis_means_straight_through():
    async with regista.turno(None, "classificazione", "m"):
        pass


async def test_two_processes_never_ask_different_models_at_once(r, clock, monkeypatch):
    monkeypatch.setattr(regista, "IDLE_GRACE_S", 0.05)
    events = []
    first_in = asyncio.Event()
    release = asyncio.Event()

    async def first():
        async with regista.turno(r, "riassunti", "big"):
            events.append("big+")
            first_in.set()
            await release.wait()
            events.append("big-")

    async def second():
        await first_in.wait()
        async with regista.turno(r, "riassunti", "small"):
            events.append("small+")

    t1, t2 = asyncio.create_task(first()), asyncio.create_task(second())
    await first_in.wait()
    await asyncio.sleep(0.1)
    st = await regista.stato(r)
    assert [x["modello"] for x in st["in_coda"]] == ["small"] and st["in_coda"][0]["attesa_s"] >= 0
    release.set()
    await asyncio.wait_for(asyncio.gather(t1, t2), 5)
    assert events == ["big+", "big-", "small+"]
    st = await regista.stato(r)
    assert st["cambi"][0]["da"] == "big" and st["cambi"][0]["a"] == "small" and st["cambi_oggi"] == 1


async def test_a_request_waiting_past_its_limit_gives_up_cleanly(r, clock, monkeypatch):
    monkeypatch.setattr(regista, "IDLE_GRACE_S", 3600)  # the loaded model keeps the card
    async with regista.turno(r, "riassunti", "big"):
        pass
    t0 = time.monotonic()
    with pytest.raises(regista.Rinuncia):
        async with regista.turno(r, "riassunti", "small", scadenza=clock() + 0.2):
            pytest.fail("never granted")
    assert time.monotonic() - t0 < 2
    assert (await regista.stato(r))["in_coda"] == []  # its ticket is gone


async def test_the_bench_is_exclusive_classification_skips_at_once_the_podcast_waits(r, clock, monkeypatch):
    async with regista.banco_esclusivo(r, "modelli-valuta"):
        with pytest.raises(regista.BancoOccupato):
            async with regista.banco_esclusivo(r, "un altro banco"):
                pass
        st = await regista.stato(r)
        assert st["banco"]["chi"] == "modelli-valuta"
        t0 = time.monotonic()
        with pytest.raises(regista.Rinuncia, match="banco"):
            async with regista.turno(r, "classificazione", "m"):
                pass
        assert time.monotonic() - t0 < 0.5  # skip, never pile up

        async def podcast():
            async with regista.turno(r, "podcast", "m", scadenza=clock() + 5):
                return "narrato"

        task = asyncio.create_task(podcast())
        await asyncio.sleep(0.1)
        assert not task.done()  # it waits for the bench
    assert await asyncio.wait_for(task, 5) == "narrato"
    st = await regista.stato(r)
    assert st["banco"] is None


async def test_the_bench_waits_for_the_running_requests_to_end(r, clock):
    release = asyncio.Event()
    inside = asyncio.Event()

    async def job():
        async with regista.turno(r, "riassunti", "m"):
            inside.set()
            await release.wait()

    t = asyncio.create_task(job())
    await inside.wait()
    entered = asyncio.Event()

    async def bench():
        async with regista.banco_esclusivo(r, "banco", poll_s=0.01):
            entered.set()

    tb = asyncio.create_task(bench())
    await asyncio.sleep(0.1)
    assert not entered.is_set()
    release.set()
    await asyncio.wait_for(asyncio.gather(t, tb), 5)
    assert entered.is_set()


async def test_a_crashed_process_lease_expires(r, clock, monkeypatch):
    monkeypatch.setattr(regista, "IDLE_GRACE_S", 0.0)
    # a process granted «big» and died: its ticket stays, its heartbeat key does not get refreshed
    dead = Biglietto(id="dead", lavoro="riassunti", rango=4, modello="big", dal=clock(), attesa_max=1800,
                     stato=CORSA)
    await r.hset(regista.BIGLIETTI, "dead", json.dumps(dead.as_dict()))
    await r.set(regista.VIVO + "dead", "1", ex=regista.TICKET_TTL_S)
    await r.hset(regista.SCHEDA, mapping={"modello": "big", "dal": clock() - 3600, "ultima_attivita": clock()})
    task = asyncio.create_task(_enter(r, "riassunti", "small"))
    await asyncio.sleep(0.1)
    assert not task.done()
    clock.offset += regista.TICKET_TTL_S + 1
    assert await asyncio.wait_for(task, 5) == "ok"
    assert all(x["lavoro"] != "dead" for x in (await regista.stato(r))["in_corso"])


async def _enter(r, lavoro, modello):
    async with regista.turno(r, lavoro, modello):
        return "ok"


async def test_redis_down_fails_open_with_a_warning(r, caplog, monkeypatch):
    monkeypatch.setattr(regista, "_last_warning", -1e12)
    r.fail = True
    async with regista.turno(r, "classificazione", "m"):
        pass
    assert "fail open" in caplog.text
    async with regista.banco_esclusivo(r, "banco"):
        pass
    assert (await regista.stato(r))["attivo"] is False


async def test_the_body_error_is_never_taken_for_a_redis_failure(r):
    with pytest.raises(ValueError):
        async with regista.turno(r, "classificazione", "m"):
            raise ValueError("the request failed")
    assert (await regista.stato(r))["in_corso"] == []


async def test_waiting_never_blocks_the_event_loop(r, clock, monkeypatch):
    monkeypatch.setattr(regista, "IDLE_GRACE_S", 3600)
    async with regista.turno(r, "riassunti", "big"):
        pass
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    t = asyncio.create_task(ticker())
    with pytest.raises(regista.Rinuncia):
        async with regista.turno(r, "riassunti", "small", scadenza=clock() + 0.3):
            pass
    t.cancel()
    with suppress(asyncio.CancelledError):
        await t
    assert ticks >= 20


async def test_a_cancelled_waiter_removes_its_ticket(r, clock, monkeypatch):
    monkeypatch.setattr(regista, "IDLE_GRACE_S", 3600)
    async with regista.turno(r, "riassunti", "big"):
        pass
    task = asyncio.create_task(_enter(r, "riassunti", "small"))
    await asyncio.sleep(0.05)
    assert len((await regista.stato(r))["in_coda"]) == 1
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    assert (await regista.stato(r))["in_coda"] == []


def test_the_translation_of_the_headlines_is_last_in_the_queue():
    assert regista.LAVORI["traduzione_notizie"].classe == "fondo"
