"""The local model through the bus (guide smbus/docs/smtrading.md, sec. 2, 3, 5), with a FAKE node and a FAKE
llama-swap (httpx MockTransport): ONLY the node, with the project's key and the job's priority, no regista turn;
NEVER back to llama-swap and the regista (owner's decision of 16/12 23:05): the node not reachable and 503
no_node_available are a pause (the job waits or gives up by its class, GpuOccupata, the bus «attenzione»)."""

import contextlib
import json
import time
import types

import httpx
import pytest

from smtrading import smmesh
from smtrading.newsllm import client, regista
from smtrading.newsllm.client import GpuOccupata, LlmRejected, LlmUnavailable, LocalLlm

KEY = "smk-segreta-abcdef123456"
NODE = "http://nodo:8471"
SWAP = "http://swap:8091"
MESH = {"url": NODE, "key": KEY, "node": "DESKTOP-175KBOO"}
OK = {"choices": [{"message": {"content": "ciao"}}], "timings": {"predicted_per_second": 50}}
NODES = {"nodes": [{"id": "n-pc", "name": "DESKTOP-175KBOO", "online": True,
                    "cards": [{"card": "gpu0", "loaded": "qwen3-4b-instruct-2507", "running": 2, "waiting": 5}]}]}


class Fake:
    """A node and a llama-swap: `node(request)` answers the node's requests, llama-swap answers 200."""

    def __init__(self, node, swap=None):
        self.node, self.swap = node, swap or (lambda r: httpx.Response(200, json=OK))
        self.calls: list[httpx.Request] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.calls.append(r)
        return self.node(r) if str(r.url).startswith(NODE) else self.swap(r)

    def to(self, base):
        return [r for r in self.calls if str(r.url).startswith(base)]


@pytest.fixture
def turni(monkeypatch):
    """The regista's turns taken (llama-swap without the bus takes one; the bus never)."""
    taken = []

    @contextlib.asynccontextmanager
    async def fake_turno(redis, lavoro, modello, *, scadenza=None):
        taken.append((lavoro, modello))
        yield

    monkeypatch.setattr(regista, "turno", fake_turno)
    return taken


def make(fake, lavoro="classificazione", mesh=MESH, **extra) -> LocalLlm:
    config = {"base_url": SWAP, "model": "qwen3-4b-instruct-2507", "lavoro": lavoro, **extra}
    if mesh is not None:
        config["smmesh"] = mesh
    return LocalLlm(config, httpx.AsyncClient(transport=httpx.MockTransport(fake)), redis=object())


def refused(r):
    raise httpx.ConnectError("refused")


BODY = {"model": "qwen3-14b", "messages": [{"role": "user", "content": "x"}], "timings_per_token": True}


async def test_chat_through_the_node_with_key_and_priority_no_turn(turni):
    fake = Fake(lambda r: httpx.Response(200, json=OK))
    src = make(fake)
    text, _secs, timings = await src.chat_timed(BODY)
    assert text == "ciao" and timings == {"predicted_per_second": 50}
    (r,) = fake.calls
    assert str(r.url) == f"{NODE}/v1/chat/completions"
    assert r.headers["authorization"] == f"Bearer {KEY}"
    assert r.headers["x-smmesh-priority"] == "critica" and r.headers["x-smmesh-max-wait"] == "150"
    # the body as llama-swap gets it today (thinking off for a hybrid model, everything else as is)
    assert json.loads(r.content) == client.without_thinking(BODY)
    assert turni == [] and src.outcome == (True, None)
    assert src.other_outcomes == {"smmesh": (True, None)}
    # the node may keep the request in its queue up to Max-Wait: the read timeout covers it
    assert r.extensions["timeout"]["read"] >= 150 + src.timeout_s
    assert r.extensions["timeout"]["connect"] == smmesh.CONNECT_TIMEOUT_S


@pytest.mark.parametrize(("lavoro", "prio", "wait"), [("fonti_eu", "alta", "180"), ("chat", "interattiva", "90"),
                                                      ("documenti", "normale", "900"), ("riassunti", "fondo", "2400"),
                                                      ("podcast", "fondo", "480")])
async def test_each_job_its_class(turni, lavoro, prio, wait):
    fake = Fake(lambda r: httpx.Response(200, json=OK))
    await make(fake, lavoro).chat(BODY)
    assert (fake.calls[0].headers["x-smmesh-priority"], fake.calls[0].headers["x-smmesh-max-wait"]) == (prio, wait)


@pytest.mark.parametrize("lavoro,extra", [
    ("podcast", {"timeout_s": 150, "scadenza": time.time() + 600}),
    ("documenti", {"timeout_s": 180}),
    ("conference_call", {}),
    ("riassunti", {}),
])
async def test_long_jobs_read_the_node_at_least_15_minutes(turni, lavoro, extra):
    """SMMesh (16/12): the node streams a long answer with no size or run-time limit; a client read timeout under
    6 minutes (better 15) cuts it. The long jobs read for at least LETTURA_LUNGA_S."""
    fake = Fake(lambda r: httpx.Response(200, json=OK))
    await make(fake, lavoro, **extra).chat_timed(BODY)
    (r,) = fake.calls
    assert smmesh.LETTURA_LUNGA_S >= 900
    assert r.extensions["timeout"]["read"] >= smmesh.LETTURA_LUNGA_S
    assert r.extensions["timeout"]["connect"] == smmesh.CONNECT_TIMEOUT_S


async def test_the_news_keep_their_short_read_timeout(turni):
    fake = Fake(lambda r: httpx.Response(200, json=OK))
    src = make(fake, "classificazione")
    await src.chat_timed(BODY)
    (r,) = fake.calls
    assert r.extensions["timeout"]["read"] == src.timeout_s + 150


async def test_podcast_deadline_past_gives_up_without_asking(turni):
    fake = Fake(lambda r: httpx.Response(200, json=OK))
    with pytest.raises(GpuOccupata):
        await make(fake, "podcast", scadenza=1.0).chat(BODY)
    assert fake.calls == []


@pytest.fixture
def clock(monkeypatch):
    """A fake clock for the bus's pause: `client._sleep` moves it on, never waits."""
    now = {"t": 1000.0, "epoch": time.time()}
    slept: list[float] = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        now["t"] += seconds
        now["epoch"] += seconds

    monkeypatch.setattr(client, "_sleep", fake_sleep)
    monkeypatch.setattr(client, "time", types.SimpleNamespace(monotonic=lambda: now["t"], time=lambda: now["epoch"]))
    return slept


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_node_off_never_falls_back_the_round_is_skipped(turni, clock, error):
    """16/12 23:05: the node not reachable is a pause, never llama-swap nor the regista; the classification gives up
    at once as with the regista's bench (GpuOccupata: the round stays due, the news stay queued)."""
    def node(r):
        raise error("off")

    fake = Fake(node)
    src = make(fake)
    with pytest.raises(GpuOccupata) as e:
        await src.chat(BODY)
    assert len(fake.to(NODE)) == 1 and fake.to(SWAP) == [] and turni == [] and clock == []
    assert "salta il giro" in str(e.value) and KEY not in str(e.value) and "nodo:8471" not in str(e.value)
    # the local model's health is left alone; the bus «attenzione» with the plain reason
    assert src.outcome is None
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}
    assert smmesh.NODO_NON_RAGGIUNGIBILE == "nodo SMMesh non raggiungibile: richieste in attesa"


async def test_node_back_clears_the_attention(turni, clock):
    answers = iter([refused, lambda r: httpx.Response(200, json=OK)])
    fake = Fake(lambda r: next(answers)(r))
    src = make(fake)
    with pytest.raises(GpuOccupata):
        await src.chat(BODY)
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}
    text, _ = await src.chat(BODY)
    assert text == "ciao" and src.other_outcomes == {"smmesh": (True, None)} and fake.to(SWAP) == []


async def test_a_job_that_waits_for_the_bench_waits_for_the_node(turni, clock):
    """chat (`aspetta_banco`) asks the node again every RIPROVA_S, as it waits while the regista's bench runs."""
    answers = iter([refused, refused, lambda r: httpx.Response(200, json=OK)])
    fake = Fake(lambda r: next(answers)(r))
    src = make(fake, "chat")
    text, _ = await src.chat(BODY)
    assert text == "ciao" and clock == [smmesh.RIPROVA_S, smmesh.RIPROVA_S]
    assert len(fake.to(NODE)) == 3 and fake.to(SWAP) == [] and turni == []
    assert src.other_outcomes == {"smmesh": (True, None)}


async def test_a_job_that_waits_gives_up_at_its_class_limit(turni, clock):
    fake = Fake(refused)
    src = make(fake, "chat")
    with pytest.raises(GpuOccupata) as e:
        await src.chat(BODY)
    limit = regista.rinuncia("chat")
    assert sum(clock) <= limit and sum(clock) > limit - 2 * smmesh.RIPROVA_S
    assert len(fake.to(NODE)) == len(clock) + 1 and fake.to(SWAP) == [] and turni == []
    assert "ha aspettato" in str(e.value)


async def test_the_podcast_waits_no_longer_than_its_deadline(turni, clock):
    fake = Fake(refused)
    src = make(fake, "podcast", scadenza=time.time() + 15)
    with pytest.raises(GpuOccupata):
        await src.chat(BODY)
    assert clock == [smmesh.RIPROVA_S] and fake.to(SWAP) == []


async def test_status_reads_with_the_node_off_mark_the_attention_and_never_ask_llama_swap():
    fake = Fake(refused, swap=lambda r: pytest.fail("never llama-swap with the bus on"))
    src = make(fake)
    assert await src.running() == {"raggiungibile": False, "caricato": None,
                                   "errore": smmesh.NODO_NON_RAGGIUNGIBILE}
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}
    assert fake.to(SWAP) == []


async def test_a_long_wait_in_the_node_queue_keeps_the_worker_job_alive(turni, monkeypatch):
    """The regista's turn ticked `job_tick` while waiting; on the bus the wait is inside the request (up to
    Max-Wait): the request beats too, else «Salute del sistema» shows the job late (review 16/12)."""
    import asyncio

    ticks = []

    async def tick(info=None):
        ticks.append(1)

    monkeypatch.setattr(smmesh, "job_tick", tick)
    monkeypatch.setattr(smmesh, "TICK_S", 0.01)

    async def slow(r):
        await asyncio.sleep(0.08)
        return httpx.Response(200, json=OK)

    src = LocalLlm({"base_url": SWAP, "model": "qwen3-4b-instruct-2507", "lavoro": "classificazione",
                    "smmesh": MESH}, httpx.AsyncClient(transport=httpx.MockTransport(slow)), redis=object())
    text, _ = await src.chat(BODY)
    assert text == "ciao" and len(ticks) >= 3


async def test_node_tried_again_on_every_request(turni, clock):
    fake = Fake(refused)
    src = make(fake)
    for _ in range(2):
        with pytest.raises(GpuOccupata):
            await src.chat(BODY)
    assert len(fake.to(NODE)) == 2 and fake.to(SWAP) == [] and turni == []


async def test_queue_timeout_is_the_regista_rinuncia_no_fallback(turni):
    fake = Fake(lambda r: httpx.Response(503, headers={"Retry-After": "30"},
                                         json={"error": {"code": "queue_timeout", "message": "busy"}}))
    src = make(fake)
    with pytest.raises(GpuOccupata):
        await src.chat(BODY)
    assert fake.to(SWAP) == [] and turni == []
    assert src.outcome is None  # the PC is fine: the connector's health is left alone


async def test_no_node_available_is_a_pause_without_llama_swap(turni, clock):
    """503 no_node_available (the PC paused or out of hours): the same pause as the node not reachable."""
    fake = Fake(lambda r: httpx.Response(503, json={"error": {"code": "no_node_available", "message": "paused"}}))
    src = make(fake)
    with pytest.raises(GpuOccupata):
        await src.chat(BODY)
    assert fake.to(SWAP) == [] and turni == [] and clock == []
    assert src.outcome is None  # the local model's health is left alone
    assert src.other_outcomes == {"smmesh": (False, "nessun nodo disponibile per qwen3-14b")}


async def test_no_node_available_a_job_that_waits_asks_again(turni, clock):
    answers = iter([httpx.Response(503, json={"error": {"code": "no_node_available"}}), httpx.Response(200, json=OK)])
    fake = Fake(lambda r: next(answers))
    src = make(fake, "chat")
    text, _ = await src.chat(BODY)
    assert text == "ciao" and clock == [smmesh.RIPROVA_S] and fake.to(SWAP) == []


def downloading(after="30"):
    return httpx.Response(503, headers={"Retry-After": after},
                          json={"error": {"code": "model_downloading", "message": "downloading"}})


async def test_model_downloading_is_a_pause_without_llama_swap(turni, clock):
    """503 model_downloading (rules v2): the bus downloads the model; a pause, not a plain error."""
    fake = Fake(lambda r: downloading())
    src = make(fake)
    with pytest.raises(GpuOccupata) as e:
        await src.chat(BODY)
    assert "SMMesh sta scaricando qwen3-14b" in str(e.value)
    assert fake.to(SWAP) == [] and turni == [] and clock == []
    assert src.outcome is None  # the local model's health is left alone
    assert src.other_outcomes == {"smmesh": (False, "SMMesh sta scaricando qwen3-14b")}


async def test_model_downloading_a_job_that_waits_asks_again_after_retry_after(turni, clock):
    answers = iter([downloading("30"), httpx.Response(200, json=OK)])
    fake = Fake(lambda r: next(answers))
    src = make(fake, "chat")
    text, _ = await src.chat(BODY)
    assert text == "ciao" and clock == [30.0] and fake.to(SWAP) == []
    assert src.other_outcomes == {"smmesh": (True, None)}


async def test_model_downloading_short_retry_after_still_waits_the_bus_pause(turni, clock):
    answers = iter([downloading("1"), httpx.Response(200, json=OK)])
    src = make(Fake(lambda r: next(answers)), "chat")
    await src.chat(BODY)
    assert clock == [smmesh.RIPROVA_S]


async def test_model_downloading_longer_than_the_job_can_wait_gives_up_at_once(turni, clock):
    fake = Fake(lambda r: downloading("3600"))
    src = make(fake, "chat")
    with pytest.raises(GpuOccupata):
        await src.chat(BODY)
    assert clock == [] and len(fake.to(NODE)) == 1 and fake.to(SWAP) == []


@pytest.mark.parametrize("status", [401, 403])
async def test_wrong_key_is_a_configuration_error_shown_on_the_connector(turni, status):
    fake = Fake(lambda r: httpx.Response(status, json={"error": {"code": "forbidden", "message": "no"}}))
    src = make(fake)
    with pytest.raises(LlmUnavailable) as e:
        await src.chat(BODY)
    assert not isinstance(e.value, GpuOccupata)
    assert fake.to(SWAP) == [] and turni == []
    ok, err = src.other_outcomes["smmesh"]
    assert ok is False and "chiave" in err and f"HTTP {status}" in err
    assert KEY not in str(e.value) and KEY not in err and "nodo:8471" not in str(e.value)


@pytest.mark.parametrize("status", [400, 413, 422])
async def test_rejected_request_is_llm_rejected(turni, status):
    fake = Fake(lambda r: httpx.Response(status, json={"error": {"code": "context_too_long"}}))
    with pytest.raises(LlmRejected):
        await make(fake).chat(BODY)
    assert fake.to(SWAP) == []


async def test_model_not_found_is_a_model_not_served(turni):
    fake = Fake(lambda r: httpx.Response(404, json={"error": {"code": "model_not_found"}}))
    src = make(fake)
    with pytest.raises(LlmUnavailable) as e:
        await src.chat(BODY)
    assert not isinstance(e.value, GpuOccupata)  # not a pause: a model to fix in the panel
    assert fake.to(SWAP) == [] and "404" in src.outcome[1] and len(fake.to(NODE)) == 1


async def test_429_waits_retry_after_then_asks_again(turni, monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(client, "_sleep", fake_sleep)
    answers = iter([httpx.Response(429, headers={"Retry-After": "7"},
                                   json={"error": {"code": "rate_limit_exceeded"}}),
                    httpx.Response(200, json=OK)])
    fake = Fake(lambda r: next(answers))
    text, _ = await make(fake).chat(BODY)
    assert text == "ciao" and sum(slept) == 7 and len(fake.to(NODE)) == 2 and fake.to(SWAP) == []


async def test_429_longer_than_the_job_can_wait_gives_up(turni, monkeypatch):
    async def fake_sleep(s):
        raise AssertionError("no wait past the job's limit")

    monkeypatch.setattr(client, "_sleep", fake_sleep)
    fake = Fake(lambda r: httpx.Response(429, headers={"Retry-After": "3600"}))
    with pytest.raises(GpuOccupata):
        await make(fake).chat(BODY)
    assert fake.to(SWAP) == []


async def test_read_timeout_on_the_node_never_falls_back(turni):
    def node(r):
        raise httpx.ReadTimeout("slow")

    fake = Fake(node)
    src = make(fake)
    with pytest.raises(LlmUnavailable):
        await src.chat(BODY)
    assert fake.to(SWAP) == [] and src.outcome[0] is False


async def test_without_the_bus_nothing_changes(turni):
    fake = Fake(lambda r: pytest.fail("the node is never called"))
    text, _ = await make(fake, mesh=None).chat(BODY)
    assert text == "ciao" and len(fake.to(SWAP)) == 1 and turni == [("classificazione", "qwen3-14b")]
    assert make(fake, mesh={"url": NODE, "key": "", "node": "x"}).mesh is None


# -- state: models, running, busy, health -------------------------------------------------------------------------

async def test_serves_model_from_the_node():
    fake = Fake(lambda r: httpx.Response(200, json={"data": [{"id": "qwen3-4b-instruct-2507"}]}))
    assert await make(fake).serves_model() is True
    assert str(fake.calls[0].url) == f"{NODE}/v1/models" and fake.calls[0].headers["authorization"] == f"Bearer {KEY}"
    other = Fake(lambda r: httpx.Response(200, json={"data": [{"id": "altro"}]}))
    assert await make(other).serves_model() is False
    bad_key = Fake(lambda r: httpx.Response(401))
    assert await make(bad_key).serves_model() is None and bad_key.to(SWAP) == []


async def test_serves_model_node_off_is_unknown_never_llama_swap():
    fake = Fake(refused, swap=lambda r: pytest.fail("never llama-swap with the bus on"))
    src = make(fake)
    assert await src.serves_model() is None
    assert fake.to(SWAP) == [] and src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}


async def test_running_from_the_node():
    fake = Fake(lambda r: httpx.Response(200, json=NODES))
    assert await make(fake).running() == {"raggiungibile": True, "caricato": True}
    assert str(fake.calls[0].url) == f"{NODE}/smmesh/v1/nodes"
    asleep = {"nodes": [{**NODES["nodes"][0], "cards": [{"loaded": "", "running": 0, "waiting": 0}]}]}
    assert await make(Fake(lambda r: httpx.Response(200, json=asleep))).running() == {
        "raggiungibile": True, "caricato": False}


async def test_running_pc_not_listed_wrong_key_and_paused():
    missing = await make(Fake(lambda r: httpx.Response(200, json={"nodes": []}))).running()
    assert missing["raggiungibile"] is False and "DESKTOP-175KBOO" in missing["errore"]
    src = make(Fake(lambda r: httpx.Response(401)))
    bad = await src.running()
    assert bad["raggiungibile"] is False and "chiave" in bad["errore"] and KEY not in bad["errore"]
    assert src.other_outcomes["smmesh"][0] is False
    paused = {"nodes": [{**NODES["nodes"][0], "paused": True}]}
    src = make(Fake(lambda r: httpx.Response(200, json=paused)))
    out = await src.running()
    assert out["raggiungibile"] is False and "pausa" in out["errore"]
    assert src.other_outcomes == {"smmesh": (False, "nessun nodo disponibile per qwen3-4b-instruct-2507")}


async def test_running_node_off_is_not_reachable_never_llama_swap():
    fake = Fake(refused, swap=lambda r: pytest.fail("never llama-swap with the bus on"))
    out = await make(fake).running()
    assert out["raggiungibile"] is False and out["errore"] == smmesh.NODO_NON_RAGGIUNGIBILE and fake.to(SWAP) == []


async def test_occupato_from_the_node_never_loads_a_model():
    fake = Fake(lambda r: httpx.Response(200, json=NODES))
    assert await make(fake).occupato() == {"occupato": True, "richieste_in_corso": 2, "in_coda": 5}
    assert [str(r.url) for r in fake.calls] == [f"{NODE}/smmesh/v1/nodes"]
    idle = {"nodes": [{**NODES["nodes"][0], "cards": [{"loaded": "", "running": 0, "waiting": 0}]}]}
    assert await make(Fake(lambda r: httpx.Response(200, json=idle))).occupato() == {
        "occupato": False, "richieste_in_corso": 0, "in_coda": 0}
    unknown = await make(Fake(lambda r: httpx.Response(500))).occupato()
    assert unknown["occupato"] is None and unknown["richieste_in_corso"] is None


async def test_occupato_node_off_is_unknown_never_llama_swap():
    fake = Fake(refused, swap=lambda r: pytest.fail("never llama-swap with the bus on"))
    src = make(fake)
    assert await src.occupato() == {"occupato": None, "richieste_in_corso": None, "in_coda": None}
    assert fake.to(SWAP) == [] and src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}


async def test_health_check_through_the_node():
    fake = Fake(lambda r: httpx.Response(200, json=NODES))
    src = make(fake)
    await src.health_check()
    assert src.outcome == (True, None) and [str(r.url) for r in fake.calls] == [f"{NODE}/smmesh/v1/nodes"]
    bad = make(Fake(lambda r: httpx.Response(403)))
    with pytest.raises(LlmUnavailable) as e:
        await bad.health_check()
    assert "chiave" in str(e.value) and KEY not in str(e.value)
    off = Fake(refused, swap=lambda r: pytest.fail("never llama-swap's /health with the bus on"))
    src = make(off)
    with pytest.raises(LlmUnavailable) as e:
        await src.health_check()
    assert smmesh.NODO_NON_RAGGIUNGIBILE in str(e.value) and off.to(SWAP) == []
    assert src.outcome == (False, smmesh.NODO_NON_RAGGIUNGIBILE)
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}


def vram_nodes(loaded="qwen3-4b-instruct-2507", **mem):
    card = {"card": "gpu0", "loaded": loaded, "running": 0, "waiting": 0, **mem}
    return {"nodes": [{"id": "n-pc", "name": "DESKTOP-175KBOO", "online": True, "cards": [card]}]}


async def test_vram_with_the_bus_from_the_pc_node_card():
    """Rules v2 (node 0.5.0): `cards[].vram_used_mb` / `vram_total_mb` / `vram_other_mb` of the PC's node; the
    model's VRAM is the card's used memory less the programs that are not engines. Never llama-swap."""
    fake = Fake(lambda r: httpx.Response(200, json=vram_nodes(vram_used_mb=9120, vram_total_mb=16311,
                                                              vram_other_mb=310)),
                swap=lambda r: pytest.fail("never llama-swap"))
    assert await make(fake).vram_mib() == {"totale": 8810, "strati": None, "scheda_mib": 16311}
    assert [str(r.url) for r in fake.calls] == [f"{NODE}/smmesh/v1/nodes"]
    assert fake.calls[0].headers["authorization"] == f"Bearer {KEY}"


async def test_vram_with_the_bus_without_other_is_the_used_memory():
    fake = Fake(lambda r: httpx.Response(200, json=vram_nodes(vram_used_mb=9120, vram_total_mb=16311)))
    assert await make(fake).vram_mib() == {"totale": 9120, "strati": None, "scheda_mib": 16311}


@pytest.mark.parametrize("nodes", [
    vram_nodes(),  # the node does not read the card (no NVIDIA): no memory fields
    vram_nodes(loaded="gemma-4-12b-it", vram_used_mb=9120, vram_total_mb=16311),  # another model on the card
    vram_nodes(loaded="", vram_used_mb=300, vram_total_mb=16311),  # asleep
])
async def test_vram_with_the_bus_unknown_is_none(nodes):
    fake = Fake(lambda r: httpx.Response(200, json=nodes), swap=lambda r: pytest.fail("never llama-swap"))
    assert await make(fake).vram_mib() is None


async def test_vram_with_the_bus_node_off_is_none_never_llama_swap():
    fake = Fake(refused, swap=lambda r: pytest.fail("never llama-swap"))
    assert await make(fake).vram_mib() is None
    assert fake.to(SWAP) == []


async def test_vram_without_the_bus_reads_llama_swap_as_before():
    fake = Fake(lambda r: pytest.fail("never the node"), swap=lambda r: httpx.Response(200, text=""))
    assert await make(fake, mesh=None).vram_mib() is None
    assert str(fake.calls[0].url) == f"{SWAP}/logs"


async def test_a_round_given_up_says_when_the_bus_wants_to_be_asked_again(turni, clock):
    """Rules v5, 503 model_downloading: a job that skips its round can wait for the Retry-After (0: not said)."""
    fake = Fake(lambda r: httpx.Response(503, headers={"Retry-After": "1800"},
                                         json={"error": {"code": "model_downloading"}}))
    with pytest.raises(GpuOccupata) as e:
        await make(fake).chat(BODY)
    assert e.value.retry_after_s == 1800 and fake.to(SWAP) == []
    with pytest.raises(GpuOccupata) as e:
        await make(Fake(refused)).chat(BODY)
    assert e.value.retry_after_s == 0
