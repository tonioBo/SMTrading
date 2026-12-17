"""Rules v3-v4 in every program that sends work to the bus (local model, calls' transcription, podcast's voice B, the
bench): the next node only when the node does not answer, a fallen request sent again once, never on an answer; 422
`model_too_large` a clear error, not asked again. FAKE nodes only."""

from datetime import UTC, datetime

import httpx
import pytest

from smtrading import smmesh
from smtrading.banco import motori
from smtrading.conferencecall.asr import AsrClient, AsrConfig, AsrUnavailable
from smtrading.newsllm.client import LlmUnavailable, LocalLlm
from smtrading.podcast import scheda

KEY = "smk-chiamanti-1234509876"
A, B = "http://a:8471", "http://b:8471"
MESH = smmesh.Mesh(url=A, key=KEY, node="DESKTOP-175KBOO", partenza=(B,))
OK_CHAT = {"choices": [{"message": {"content": "ciao"}}]}
MSG_422 = "il modello richiesto (600 GB) non sta su nessuna scheda del bus"
TOO_LARGE = {"error": {"code": "model_too_large", "message": MSG_422, "type": "invalid_request_error"}}
WAV = b"RIFF" + b"\x00" * 400


class Nodes:
    def __init__(self, **by_host):
        self.by_host = {f"http://{k}:8471": v for k, v in by_host.items()}
        self.calls: list[str] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        h = f"{r.url.scheme}://{r.url.host}:{r.url.port}"
        self.calls.append(f"{h}{r.url.path}")
        what = self.by_host.get(h)
        if what is None:
            raise httpx.ConnectError("refused")
        if isinstance(what, type) and issubclass(what, Exception):
            raise what("giù")
        return what(r)


def client(nodes) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(nodes))


def llm(nodes, lavoro="classificazione") -> LocalLlm:
    return LocalLlm({"base_url": "http://swap:8091", "model": "qwen4-35b-a3b-iq3", "lavoro": lavoro,
                     "smmesh": MESH.as_config()}, client(nodes), redis=object())


# -- local model --------------------------------------------------------------------------------------------------

async def test_local_model_first_node_refused_goes_to_the_second():
    nodes = Nodes(b=lambda r: httpx.Response(200, json=OK_CHAT))
    text, _ = await llm(nodes).chat({"model": "qwen4-35b-a3b-iq3", "messages": []})
    assert text == "ciao"
    assert nodes.calls == [f"{A}/v1/chat/completions", f"{B}/v1/chat/completions"]


async def test_local_model_503_from_the_first_never_changes_node():
    nodes = Nodes(a=lambda r: httpx.Response(503, json={"error": {"code": "queue_timeout"}}),
                  b=lambda r: httpx.Response(200, json=OK_CHAT))
    with pytest.raises(Exception):  # noqa: B017 - GpuOccupata, the round ends
        await llm(nodes).chat({"model": "qwen4-35b-a3b-iq3", "messages": []})
    assert nodes.calls == [f"{A}/v1/chat/completions"]


async def test_local_model_node_fallen_mid_answer_sent_again_once():
    nodes = Nodes(a=httpx.RemoteProtocolError, b=lambda r: httpx.Response(200, json=OK_CHAT))
    text, _ = await llm(nodes).chat({"model": "qwen4-35b-a3b-iq3", "messages": []})
    assert text == "ciao" and len(nodes.calls) == 2


async def test_local_model_too_large_is_a_clear_error_on_the_bus_never_asked_again():
    nodes = Nodes(a=lambda r: httpx.Response(422, json=TOO_LARGE))
    m = llm(nodes)
    with pytest.raises(LlmUnavailable) as e:
        await m.chat({"model": "qwen4-35b-a3b-iq3", "messages": []})
    msg = MSG_422  # the node's message, as it is
    assert msg in str(e.value)
    assert m.other_outcomes[smmesh.CONNECTOR] == (False, msg)
    assert nodes.calls == [f"{A}/v1/chat/completions"]  # one request, not asked again


async def test_local_model_serves_model_through_the_next_node():
    nodes = Nodes(b=lambda r: httpx.Response(200, json={"data": [{"id": "qwen4-35b-a3b-iq3"}]}))
    assert await llm(nodes).serves_model() is True
    assert nodes.calls == [f"{A}/v1/models", f"{B}/v1/models"]


async def test_local_model_no_node_answers_is_a_pause():
    nodes = Nodes()
    m = llm(nodes)
    assert await m.serves_model() is None
    assert m.other_outcomes[smmesh.CONNECTOR] == (False, smmesh.NODO_NON_RAGGIUNGIBILE)


# -- calls' transcription ------------------------------------------------------------------------------------------

def asr(nodes) -> AsrClient:
    return AsrClient(AsrConfig.of({"base_url": "http://swap:8091"}), client(nodes), object(), mesh=MESH)


async def test_asr_first_node_refused_goes_to_the_second():
    nodes = Nodes(b=lambda r: httpx.Response(200, json={"text": "buongiorno"}))
    assert await asr(nodes).trascrivi(b"RIFF", "call.mp3") == "buongiorno"
    assert nodes.calls == [f"{A}/v1/audio/transcriptions", f"{B}/v1/audio/transcriptions"]


async def test_asr_model_too_large():
    nodes = Nodes(a=lambda r: httpx.Response(422, json=TOO_LARGE))
    a = asr(nodes)
    with pytest.raises(AsrUnavailable, match=r"il modello richiesto \(600 GB\) non sta su nessuna scheda"):
        await a.trascrivi(b"RIFF", "call.mp3")
    assert len(nodes.calls) == 1


async def test_asr_stato_through_the_next_node():
    a = asr(Nodes(b=lambda r: httpx.Response(200, json={"data": [{"id": a.config.model}]})))
    assert (await a.stato())["disponibile"] is True


# -- podcast's voice B ---------------------------------------------------------------------------------------------

F = scheda.Finestra(turno_entro=1600.0, voce_entro=1960.0)
SEG = [{"tipo": "apertura", "testo": "Benvenuti."}]


def voce(speech_a, speech_b):
    def eta(r):
        return httpx.Response(200, json={"model": "voxcpm2", "eta_s": 60, "node": "x"})

    def node(speech):
        def handler(r):
            if r.url.path == "/smmesh/v1/eta":
                return eta(r)
            if isinstance(speech, type):
                raise speech("giù")
            return speech
        return handler

    return Nodes(a=node(speech_a), b=node(speech_b))


async def test_voice_b_node_fallen_mid_episode_sent_again_once():
    ok = httpx.Response(200, content=WAV, headers={"content-type": "audio/wav", "X-Smmesh-Node": "Luca - Fisso"})
    nodes = voce(httpx.ReadError, ok)
    b = await scheda.leggi(client(nodes), MESH, "usa", SEG, 7, F, clock=lambda: 1000.0)
    assert b.wav == WAV and b.nodo == "Luca - Fisso"
    assert nodes.calls == [f"{A}/smmesh/v1/eta", f"{A}/v1/audio/speech", f"{B}/v1/audio/speech"]


async def test_voice_b_503_never_changes_node():
    nodes = voce(httpx.Response(503, json={"error": {"code": "no_node_available"}}),
                 httpx.Response(200, content=WAV, headers={"content-type": "audio/wav"}))
    with pytest.raises(scheda.VoceBNonDisponibile) as e:
        await scheda.leggi(client(nodes), MESH, "usa", SEG, 7, F, clock=lambda: 1000.0)
    assert isinstance(e.value.causa, smmesh.NessunNodo)
    assert nodes.calls == [f"{A}/smmesh/v1/eta", f"{A}/v1/audio/speech"]


async def test_voice_b_model_too_large_named_and_on_the_bus():
    from smtrading.podcast import servizio

    nodes = voce(httpx.Response(422, json=TOO_LARGE), httpx.Response(200, content=WAV))
    with pytest.raises(scheda.VoceBNonDisponibile) as e:
        await scheda.leggi(client(nodes), MESH, "usa", SEG, 7, F, clock=lambda: 1000.0)
    assert isinstance(e.value.causa, smmesh.ModelloTroppoGrande)
    assert servizio._salute_b(e.value) == MSG_422


# -- the bench -----------------------------------------------------------------------------------------------------

async def test_bench_first_node_refused_goes_to_the_second():
    nodes = Nodes(b=lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5]}]}))
    c = motori.Contesto(http=client(nodes), llm_url="http://swap:8091", fonte=None,
                        fino_a=datetime(2026, 12, 17, tzinfo=UTC), asr_url=None, mesh=MESH.with_lease("l-1"))
    vecs, _ = await motori.embedding(c, "qwen3-embedding-4b", ["x"])
    assert vecs == [[0.5]] and nodes.calls == [f"{A}/v1/embeddings", f"{B}/v1/embeddings"]


# -- the news job's probe: the bus can serve the model, not only the PC's node -------------------------------------

def nodes_body(pc_online=True, pc_paused=False, luca_models=("qwen4-35b-a3b-iq3",)):
    return {"nodes": [
        {"id": "n-pc", "name": "DESKTOP-175KBOO", "version": "0.6.0", "online": pc_online, "paused": pc_paused,
         "models": ["qwen4-35b-a3b-iq3"], "cards": [{"card": "gpu0", "loaded": None, "running": 0, "waiting": 0}]},
        {"id": "n-luca", "name": "Luca - Fisso", "version": "0.6.0", "online": True, "paused": False,
         "models": list(luca_models), "cards": [{"card": "gpu0", "loaded": "qwen4-35b-a3b-iq3", "running": 0,
                                                 "waiting": 0}]}]}


@pytest.mark.parametrize("pc", [{"pc_online": False}, {"pc_paused": True}])
async def test_probe_pc_node_down_another_node_has_the_model_the_round_goes(pc):
    """Rules v4: where the work runs is the bus's business; the PC's node off or paused with another node serving
    the model must not stop the news rounds (the job sends only when `running` says reachable)."""
    nodes = Nodes(b=lambda r: httpx.Response(200, json=nodes_body(**pc)))
    m = llm(nodes)
    out = await m.running()
    assert out["raggiungibile"] is True and out["caricato"] is True
    assert nodes.calls == [f"{A}/smmesh/v1/nodes", f"{B}/smmesh/v1/nodes"]


async def test_probe_pc_node_paused_and_nobody_else_has_the_model_is_still_a_pause():
    nodes = Nodes(a=lambda r: httpx.Response(200, json=nodes_body(pc_paused=True, luca_models=("qwen3.5:4b",))))
    m = llm(nodes)
    out = await m.running()
    assert out["raggiungibile"] is False
    assert m.other_outcomes[smmesh.CONNECTOR] == (False, smmesh.nessun_nodo("qwen4-35b-a3b-iq3"))
