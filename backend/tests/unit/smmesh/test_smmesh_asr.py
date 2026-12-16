"""The transcription of the results calls through the bus (guide sec. 2: `POST /v1/audio/transcriptions` on the node,
same multipart, `normale` / 900 s, no regista turn), with a FAKE node; llama-swap and the regista only when the node
does not take the connection."""

import contextlib

import httpx
import pytest

from smtrading import smmesh
from smtrading.conferencecall.asr import AsrClient, AsrConfig, AsrUnavailable
from smtrading.newsllm import regista

KEY = "smk-asr-0987654321"
NODE = "http://nodo:8471"
SWAP = "http://swap:8091"
MESH = smmesh.Mesh(url=NODE, key=KEY, node="DESKTOP-175KBOO")


@pytest.fixture
def turni(monkeypatch):
    taken = []

    @contextlib.asynccontextmanager
    async def fake_turno(redis, lavoro, modello, *, scadenza=None):
        taken.append(lavoro)
        yield

    monkeypatch.setattr(regista, "turno", fake_turno)
    return taken


def make(handler, base_url=SWAP, mesh=MESH) -> tuple[AsrClient, list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def record(r):
        calls.append(r)
        return handler(r)

    http = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return AsrClient(AsrConfig.of({"base_url": base_url}), http, object(), mesh=mesh), calls


async def test_transcription_through_the_node(turni):
    asr, calls = make(lambda r: httpx.Response(200, json={"text": " buongiorno "}))
    assert await asr.trascrivi(b"RIFF", "call.mp3", language="en") == "buongiorno"
    (r,) = calls
    assert str(r.url) == f"{NODE}/v1/audio/transcriptions"
    assert r.headers["authorization"] == f"Bearer {KEY}"
    assert r.headers["x-smmesh-priority"] == "normale" and r.headers["x-smmesh-max-wait"] == "900"
    assert b'name="file"; filename="call.mp3"' in r.content and b"whisper-large-v3-turbo" in r.content
    assert r.extensions["timeout"]["read"] >= 900 + asr.config.timeout_s
    assert turni == []


async def test_configured_by_the_bus_alone(turni):
    asr, _ = make(lambda r: httpx.Response(200, json={"text": "ok"}), base_url="")
    assert asr.configurato
    assert await asr.trascrivi(b"x", "a.mp3") == "ok"


async def test_node_off_falls_back_with_the_regista(turni):
    def handler(r):
        if str(r.url).startswith(NODE):
            raise httpx.ConnectError("off")
        return httpx.Response(200, json={"text": "dal PC"})

    asr, calls = make(handler)
    assert await asr.trascrivi(b"x", "a.mp3") == "dal PC"
    assert [str(r.url).split("/v1")[0] for r in calls] == [NODE, SWAP]
    assert "authorization" not in calls[1].headers and turni == ["conference_call"]


async def test_node_off_and_no_llama_swap_is_unavailable(turni):
    def handler(r):
        raise httpx.ConnectError("off")

    asr, calls = make(handler, base_url="")
    with pytest.raises(AsrUnavailable):
        await asr.trascrivi(b"x", "a.mp3")
    assert len(calls) == 1


@pytest.mark.parametrize(("response", "words"), [
    (httpx.Response(503, json={"error": {"code": "queue_timeout"}}), "attesa"),
    (httpx.Response(503, json={"error": {"code": "no_node_available"}}), "pausa"),
    (httpx.Response(401), "chiave"),
    (httpx.Response(403), "chiave"),
    (httpx.Response(429, headers={"Retry-After": "30"}), "limite"),
])
async def test_node_answers_never_fall_back(turni, response, words):
    asr, calls = make(lambda r: response)
    with pytest.raises(AsrUnavailable) as e:
        await asr.trascrivi(b"x", "a.mp3")
    assert words in str(e.value) and KEY not in str(e.value) and "nodo:8471" not in str(e.value)
    assert len(calls) == 1 and turni == []


async def test_stato_from_the_node():
    asr, calls = make(lambda r: httpx.Response(200, json={"data": [{"id": "whisper-large-v3-turbo"}]}))
    assert await asr.stato() == {"configurato": True, "disponibile": True, "errore": None}
    assert [str(r.url) for r in calls] == [f"{NODE}/v1/models"]
    assert calls[0].headers["authorization"] == f"Bearer {KEY}"
    missing, _ = make(lambda r: httpx.Response(200, json={"data": [{"id": "altro"}]}))
    out = await missing.stato()
    assert out["disponibile"] is False and "whisper-large-v3-turbo" in out["errore"]
    bad, _ = make(lambda r: httpx.Response(401))
    out = await bad.stato()
    assert out["disponibile"] is False and "chiave" in out["errore"]


async def test_stato_node_off_asks_llama_swap():
    def handler(r):
        if str(r.url).startswith(NODE):
            raise httpx.ConnectError("off")
        return httpx.Response(200)

    asr, calls = make(handler)
    assert (await asr.stato())["disponibile"] is True
    assert str(calls[1].url) == f"{SWAP}/health"


async def test_a_long_wait_in_the_node_queue_keeps_the_worker_job_alive(turni, monkeypatch):
    """Up to 900 s in the node's queue inside one request: it beats `job_tick` meanwhile (review 16/12)."""
    import asyncio

    ticks = []

    async def tick(info=None):
        ticks.append(1)

    monkeypatch.setattr(smmesh, "job_tick", tick)
    monkeypatch.setattr(smmesh, "TICK_S", 0.01)

    async def slow(r):
        await asyncio.sleep(0.08)
        return httpx.Response(200, json={"text": "ok"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    asr = AsrClient(AsrConfig.of({"base_url": SWAP}), http, object(), mesh=MESH)
    assert await asr.trascrivi(b"RIFF", "call.mp3") == "ok"
    assert len(ticks) >= 3 and turni == []
