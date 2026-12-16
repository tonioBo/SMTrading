"""The local model through the bus (guide smbus/docs/smtrading.md, sec. 2, 3, 5), with a FAKE node and a FAKE
llama-swap (httpx MockTransport): the node first with the project's key and the job's priority, no regista turn;
back to llama-swap and the regista ONLY when the node does not take the connection."""

import contextlib
import json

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
    """The regista's turns taken (the fallback takes one; the bus never)."""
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


async def test_podcast_deadline_past_gives_up_without_asking(turni):
    fake = Fake(lambda r: httpx.Response(200, json=OK))
    with pytest.raises(GpuOccupata):
        await make(fake, "podcast", scadenza=1.0).chat(BODY)
    assert fake.calls == []


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_node_off_falls_back_to_llama_swap_and_the_regista(turni, error):
    def node(r):
        raise error("off")

    fake = Fake(node)
    src = make(fake)
    text, _secs = await src.chat(BODY)
    assert text == "ciao"
    assert len(fake.to(NODE)) == 1 and len(fake.to(SWAP)) == 1
    swap = fake.to(SWAP)[0]
    assert "authorization" not in swap.headers and "x-smmesh-priority" not in swap.headers
    assert turni == [("classificazione", "qwen3-14b")]
    # the bus is on but its node is not reachable: «attenzione» on the bus (review 16/12), the local model is fine
    assert src.outcome == (True, None)
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}
    assert "nodo non raggiungibile, uso la scheda diretta" in smmesh.NODO_NON_RAGGIUNGIBILE


async def test_node_back_clears_the_attention(turni):
    answers = iter([refused, lambda r: httpx.Response(200, json=OK)])
    fake = Fake(lambda r: next(answers)(r))
    src = make(fake)
    await src.chat(BODY)
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}
    await src.chat(BODY)
    assert src.other_outcomes == {"smmesh": (True, None)}


async def test_status_reads_with_the_node_off_also_mark_the_attention():
    fake = Fake(refused, swap=lambda r: httpx.Response(200, json={"running": []}))
    src = make(fake)
    await src.running()
    assert src.other_outcomes == {"smmesh": (False, smmesh.NODO_NON_RAGGIUNGIBILE)}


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


async def test_node_tried_again_on_every_request(turni):
    fake = Fake(refused)
    src = make(fake)
    await src.chat(BODY)
    await src.chat(BODY)
    assert len(fake.to(NODE)) == 2 and len(fake.to(SWAP)) == 2


async def test_queue_timeout_is_the_regista_rinuncia_no_fallback(turni):
    fake = Fake(lambda r: httpx.Response(503, headers={"Retry-After": "30"},
                                         json={"error": {"code": "queue_timeout", "message": "busy"}}))
    src = make(fake)
    with pytest.raises(GpuOccupata):
        await src.chat(BODY)
    assert fake.to(SWAP) == [] and turni == []
    assert src.outcome is None  # the PC is fine: the connector's health is left alone


async def test_no_node_available_is_the_pc_off_without_llama_swap(turni):
    fake = Fake(lambda r: httpx.Response(503, json={"error": {"code": "no_node_available", "message": "paused"}}))
    src = make(fake)
    with pytest.raises(LlmUnavailable) as e:
        await src.chat(BODY)
    assert not isinstance(e.value, GpuOccupata)
    assert fake.to(SWAP) == [] and turni == []
    assert src.outcome[0] is False and "pausa" in src.outcome[1]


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
    with pytest.raises(LlmUnavailable):
        await src.chat(BODY)
    assert fake.to(SWAP) == [] and "404" in src.outcome[1]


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


async def test_serves_model_node_off_asks_llama_swap():
    fake = Fake(refused, swap=lambda r: httpx.Response(200, json={"data": [{"id": "qwen3-4b-instruct-2507"}]}))
    assert await make(fake).serves_model() is True
    assert str(fake.to(SWAP)[0].url) == f"{SWAP}/v1/models"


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
    out = await make(Fake(lambda r: httpx.Response(200, json=paused))).running()
    assert out["raggiungibile"] is False and "pausa" in out["errore"]


async def test_running_node_off_asks_llama_swap():
    fake = Fake(refused, swap=lambda r: httpx.Response(200, json={"running": []}))
    assert await make(fake).running() == {"raggiungibile": True, "caricato": False}
    assert str(fake.to(SWAP)[0].url) == f"{SWAP}/running"


async def test_occupato_from_the_node_never_loads_a_model():
    fake = Fake(lambda r: httpx.Response(200, json=NODES))
    assert await make(fake).occupato() == {"occupato": True, "richieste_in_corso": 2, "in_coda": 5}
    assert [str(r.url) for r in fake.calls] == [f"{NODE}/smmesh/v1/nodes"]
    idle = {"nodes": [{**NODES["nodes"][0], "cards": [{"loaded": "", "running": 0, "waiting": 0}]}]}
    assert await make(Fake(lambda r: httpx.Response(200, json=idle))).occupato() == {
        "occupato": False, "richieste_in_corso": 0, "in_coda": 0}
    unknown = await make(Fake(lambda r: httpx.Response(500))).occupato()
    assert unknown["occupato"] is None and unknown["richieste_in_corso"] is None


async def test_occupato_node_off_asks_llama_swap():
    fake = Fake(refused, swap=lambda r: httpx.Response(200, json={"running": []}))
    assert await make(fake).occupato() == {"occupato": False, "richieste_in_corso": 0}


async def test_health_check_through_the_node():
    fake = Fake(lambda r: httpx.Response(200, json=NODES))
    src = make(fake)
    await src.health_check()
    assert src.outcome == (True, None) and [str(r.url) for r in fake.calls] == [f"{NODE}/smmesh/v1/nodes"]
    bad = make(Fake(lambda r: httpx.Response(403)))
    with pytest.raises(LlmUnavailable) as e:
        await bad.health_check()
    assert "chiave" in str(e.value) and KEY not in str(e.value)
    off = Fake(refused, swap=lambda r: httpx.Response(200))
    await make(off).health_check()
    assert str(off.to(SWAP)[0].url) == f"{SWAP}/health"


async def test_vram_stays_on_llama_swap():
    fake = Fake(lambda r: pytest.fail("never the node"), swap=lambda r: httpx.Response(200, text=""))
    assert await make(fake).vram_mib() is None
    assert str(fake.calls[0].url) == f"{SWAP}/logs"
