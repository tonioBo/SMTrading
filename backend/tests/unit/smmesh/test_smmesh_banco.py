"""The bench through the bus (guide sec. 4): its requests to the PC's node carry the lease; NEVER llama-swap with the
bus on (16/12 23:05: the node not reachable is Irraggiungibile); the VRAM is «n.d.» (the node does not expose it).
FAKE node and llama-swap."""

from datetime import UTC, datetime

import httpx
import pytest

from smtrading import smmesh
from smtrading.banco import motori
from smtrading.newsllm.client import LocalLlm

KEY = "smk-banco-1122334455"
NODE = "http://nodo:8471"
SWAP = "http://swap:8091"
LEASED = smmesh.Mesh(url=NODE, key=KEY, node="DESKTOP-175KBOO", lease="l-7")
EMB = {"data": [{"index": 0, "embedding": [0.1, 0.2]}]}


def ctx(handler, mesh=LEASED, asr_url=SWAP):
    calls = []

    def record(r):
        calls.append(r)
        return handler(r)

    c = motori.Contesto(http=httpx.AsyncClient(transport=httpx.MockTransport(record)), llm_url=SWAP, fonte=None,
                        fino_a=datetime(2026, 12, 16, tzinfo=UTC), asr_url=asr_url, mesh=mesh)
    return c, calls


async def test_embedding_through_the_node_with_the_lease():
    c, calls = ctx(lambda r: httpx.Response(200, json=EMB))
    vecs, _ = await motori.embedding(c, "qwen3-embedding-4b", ["x"])
    assert vecs == [[0.1, 0.2]]
    (r,) = calls
    assert str(r.url) == f"{NODE}/v1/embeddings"
    assert r.headers["x-smmesh-lease"] == "l-7" and r.headers["authorization"] == f"Bearer {KEY}"
    assert r.headers["x-smmesh-priority"] == "fondo"


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_embedding_node_off_never_asks_llama_swap(error):
    def handler(r):
        if str(r.url).startswith(NODE):
            raise error("off")
        pytest.fail("never llama-swap with the bus on")

    c, calls = ctx(handler)
    with pytest.raises(motori.Irraggiungibile) as e:
        await motori.embedding(c, "m", ["x"])
    assert smmesh.NODO_NON_RAGGIUNGIBILE in str(e.value) and KEY not in str(e.value)
    assert [str(r.url) for r in calls] == [f"{NODE}/v1/embeddings"]


async def test_transcription_node_off_never_asks_llama_swap():
    def handler(r):
        if str(r.url).startswith(NODE):
            raise httpx.ConnectError("off")
        pytest.fail("never llama-swap with the bus on")

    c, calls = ctx(handler)
    with pytest.raises(motori.Irraggiungibile):
        await motori.trascrivi(c, b"RIFF", "whisper-large-v3-turbo")
    assert [str(r.url) for r in calls] == [f"{NODE}/v1/audio/transcriptions"]


async def test_embedding_node_error_never_falls_back():
    c, calls = ctx(lambda r: httpx.Response(503, json={"error": {"code": "no_node_available"}}))
    with pytest.raises(motori.Irraggiungibile):
        await motori.embedding(c, "m", ["x"])
    assert len(calls) == 1


async def test_without_the_bus_llama_swap_as_before():
    c, calls = ctx(lambda r: httpx.Response(200, json=EMB), mesh=None)
    await motori.embedding(c, "m", ["x"])
    assert str(calls[0].url) == f"{SWAP}/v1/embeddings" and "authorization" not in calls[0].headers
    assert c.llm_bus() == {}


async def test_transcription_on_llama_swap_url_goes_through_the_node():
    c, calls = ctx(lambda r: httpx.Response(200, json={"text": "ciao"}))
    text, _ = await motori.trascrivi(c, b"RIFF", "whisper-large-v3-turbo")
    assert text == "ciao" and str(calls[0].url) == f"{NODE}/v1/audio/transcriptions"
    assert calls[0].headers["x-smmesh-lease"] == "l-7"


async def test_transcription_on_another_server_stays_there():
    c, calls = ctx(lambda r: httpx.Response(200, json={"text": "ciao"}), asr_url="http://altro:9000")
    await motori.trascrivi(c, b"RIFF", "w")
    assert str(calls[0].url) == "http://altro:9000/v1/audio/transcriptions"


async def test_bench_chat_carries_the_lease_and_the_vram_from_the_node():
    c, calls = ctx(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}))
    src = LocalLlm({"base_url": SWAP, "model": "m", "lavoro": "banco", **c.llm_bus()}, c.http)
    text, _ = await src.chat({"model": "m", "messages": []})
    assert text == "ok" and calls[-1].headers["x-smmesh-lease"] == "l-7"
    assert str(calls[-1].url) == f"{NODE}/v1/chat/completions"
    n = len(calls)
    # the node does not list the PC here: «n.d.», asked only to the node (never llama-swap's /logs)
    assert await src.vram_mib() is None
    assert [str(r.url) for r in calls[n:]] == [f"{NODE}/smmesh/v1/nodes"]


async def test_bench_chat_node_off_never_asks_llama_swap():
    from smtrading.newsllm.client import GpuOccupata

    def handler(r):
        if str(r.url).startswith(NODE):
            raise httpx.ConnectError("off")
        pytest.fail("never llama-swap with the bus on")

    c, calls = ctx(handler)
    src = LocalLlm({"base_url": SWAP, "model": "m", "lavoro": "banco", **c.llm_bus()}, c.http)
    with pytest.raises(GpuOccupata):
        await src.chat({"model": "m", "messages": []})
    assert [str(r.url) for r in calls] == [f"{NODE}/v1/chat/completions"]


def test_tables_show_n_d_for_a_vram_nobody_read():
    from smtrading.banco.rapporto import rapporto, tabella
    from smtrading.newsllm import valuta

    row = {"uso": "sentiment", "modello": "qwen3-14b", "stato": "ok", "punteggio": 80.0, "vram_mib": None,
           "secondi": {"primo": 1.0}}
    assert "n.d." in tabella(rapporto([row], fino_a=datetime(2026, 12, 16, tzinfo=UTC), n=None))
    assert "n.d." in valuta.tabella([{"modello": "qwen3-14b", "vram_mib": None}])


async def test_cli_bench_with_the_bus_leases_the_node_instead_of_the_regista(monkeypatch):
    """`modelli-valuta` with the bus on: the lease of the PC's node (POST … DELETE), not the regista's bench; the
    bench's chat goes to the node with the lease."""
    import contextlib
    import io
    import json

    from smtrading import cli
    from smtrading.banco import dati
    from smtrading.newsllm import regista

    @contextlib.asynccontextmanager
    async def no_regista(redis, chi, **kw):
        raise AssertionError("the regista's bench is not used with the bus")
        yield

    async def bus(sessionmaker):
        return smmesh.Mesh(url=NODE, key=KEY, node="DESKTOP-175KBOO")

    async def model_config(session):
        return SWAP, "qwen3-4b-instruct-2507", 60.0

    class Session:
        async def rollback(self):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(regista, "banco_esclusivo", no_regista)
    monkeypatch.setattr(cli, "_bus", bus)
    monkeypatch.setattr(cli.newsllm_settings, "model_config", model_config)
    monkeypatch.setattr(dati, "DbFonte", lambda s: None)
    calls = []

    def handler(r):
        calls.append((r.method, str(r.url), r.headers.get("x-smmesh-lease")))
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json={"nodes": [{"id": "n-pc", "name": "DESKTOP-175KBOO"}]})
        if r.url.path == "/smmesh/v1/leases":
            return httpx.Response(201, json={"id": "l-3"}) if r.method == "POST" else httpx.Response(204)
        if r.url.path == "/logs":
            return httpx.Response(200, text="")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"umore": "neutro", "ironico": False})}}]})

    args = cli.build_parser().parse_args(["modelli-valuta", "--uso", "sentiment", "--modello", "qwen3-14b"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        code, _ = await cli.run_modelli_valuta(args, lambda: Session(), http, now=datetime(2026, 12, 16, tzinfo=UTC),
                                               out=io.StringIO(), redis=object())
    assert code == 0
    assert calls[1][:2] == ("POST", f"{NODE}/smmesh/v1/leases") and calls[-1][:2] == ("DELETE", f"{NODE}/smmesh/v1/leases")
    chats = [c for c in calls if c[1].endswith("/v1/chat/completions")]
    assert chats and all(c[1].startswith(NODE) and c[2] == "l-3" for c in chats)
    assert not any(c[1].startswith(SWAP) for c in calls)  # nothing to llama-swap, its /logs (the VRAM) included
