"""M1 (review of 16/12): the connector `smmesh` ON with settings that cannot be read (the key not decryptable, the
project's key missing) is an error shown on the bus («Connettori», «Salute del sistema»), NEVER llama-swap and the
regista (rules v2, «Nessun ripiego»); the connector OFF is llama-swap as before. FAKE session, FAKE node."""

import contextlib
import types

import httpx
import pytest

from smtrading import smmesh
from smtrading.conferencecall.asr import AsrClient, AsrConfig, AsrUnavailable
from smtrading.connectors import service
from smtrading.newsllm import regista
from smtrading.newsllm.client import GpuOccupata, LlmUnavailable, LocalLlm

KEY = "smk-config-1122334455"


class Session:
    def __init__(self, conn):
        self.conn = conn

    async def get(self, model, name):
        assert name == smmesh.CONNECTOR
        return self.conn


def stored(monkeypatch, config=None, error=None):
    async def get_connector_config(session, name):
        if error is not None:
            raise error
        return config or {}

    monkeypatch.setattr(service, "get_connector_config", get_connector_config)


async def test_off_is_none_whatever_its_settings(monkeypatch):
    stored(monkeypatch, error=ValueError("never read"))
    assert await smmesh.load(Session(None)) is None
    assert await smmesh.load(Session(types.SimpleNamespace(enabled=False))) is None
    assert await smmesh.carica(Session(types.SimpleNamespace(enabled=False))) == (None, None)


async def test_on_with_the_key_is_the_mesh(monkeypatch):
    stored(monkeypatch, {"project_key": KEY})
    mesh = await smmesh.load(Session(types.SimpleNamespace(enabled=True)))
    assert mesh is not None and mesh.key == KEY


@pytest.mark.parametrize("error", [ValueError("bad token"), Exception("InvalidToken")])
async def test_on_and_not_decryptable_is_an_error_not_llama_swap(monkeypatch, error):
    stored(monkeypatch, error=error)
    on = Session(types.SimpleNamespace(enabled=True))
    with pytest.raises(smmesh.ConfigIllegibile) as e:
        await smmesh.load(on)
    assert str(e.value) == smmesh.CONFIG_ILLEGGIBILE and not isinstance(e.value, smmesh.InAttesa)
    assert await smmesh.carica(on) == (None, smmesh.CONFIG_ILLEGGIBILE)


async def test_on_without_the_key_is_an_error_not_llama_swap(monkeypatch):
    stored(monkeypatch, {"base_url": "http://nodo:8471"})
    with pytest.raises(smmesh.ConfigIllegibile) as e:
        await smmesh.load(Session(types.SimpleNamespace(enabled=True)))
    assert str(e.value) == smmesh.CONFIG_SENZA_CHIAVE


async def test_local_llm_session_config_marks_the_bus_broken(monkeypatch):
    stored(monkeypatch, error=ValueError("bad token"))
    extra = await LocalLlm.session_config(Session(types.SimpleNamespace(enabled=True)))
    assert extra == {"smmesh": {"errore": smmesh.CONFIG_ILLEGGIBILE}}
    stored(monkeypatch, error=ValueError("never read"))
    assert await LocalLlm.session_config(Session(types.SimpleNamespace(enabled=False))) == {}


@pytest.fixture
def broken(monkeypatch):
    """A LocalLlm with the bus on and its settings unreadable; any request (llama-swap or the node) and any regista
    turn fail the test."""
    calls = []

    def handler(r):
        calls.append(str(r.url))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ciao"}}]})

    @contextlib.asynccontextmanager
    async def no_turn(*a, **kw):
        raise AssertionError("never the regista with the bus on")
        yield

    monkeypatch.setattr(regista, "turno", no_turn)
    src = LocalLlm({"base_url": "http://swap:8091", "model": "qwen3-4b-instruct-2507", "lavoro": "chat",
                    "smmesh": {"errore": smmesh.CONFIG_ILLEGGIBILE}},
                   httpx.AsyncClient(transport=httpx.MockTransport(handler)), redis=object())
    return src, calls


async def test_chat_with_the_bus_broken_is_an_error_never_llama_swap(broken):
    src, calls = broken
    with pytest.raises(LlmUnavailable) as e:
        await src.chat({"model": "qwen3-14b", "messages": []})
    assert not isinstance(e.value, GpuOccupata)  # a configuration mistake, not a pause
    assert smmesh.CONFIG_ILLEGGIBILE in str(e.value)
    assert calls == []
    assert src.other_outcomes == {"smmesh": (False, smmesh.CONFIG_ILLEGGIBILE)}


async def test_status_reads_with_the_bus_broken_never_llama_swap(broken):
    src, calls = broken
    assert await src.serves_model() is None
    assert await src.running() == {"raggiungibile": False, "caricato": None, "errore": smmesh.CONFIG_ILLEGGIBILE}
    assert await src.occupato() == {"occupato": None, "richieste_in_corso": None, "in_coda": None}
    assert await src.vram_mib() is None
    with pytest.raises(LlmUnavailable):
        await src.health_check()
    assert calls == []
    assert src.other_outcomes == {"smmesh": (False, smmesh.CONFIG_ILLEGGIBILE)}


async def test_asr_with_the_bus_broken_never_base_url():
    calls = []

    def handler(r):
        calls.append(str(r.url))
        return httpx.Response(200, json={"text": "dal PC"})

    asr = AsrClient(AsrConfig.of({"base_url": "http://swap:8091"}),
                    httpx.AsyncClient(transport=httpx.MockTransport(handler)), object(),
                    mesh_errore=smmesh.CONFIG_ILLEGGIBILE)
    assert asr.configurato
    with pytest.raises(AsrUnavailable) as e:
        await asr.trascrivi(b"x", "a.mp3")
    assert smmesh.CONFIG_ILLEGGIBILE in str(e.value)
    assert await asr.stato() == {"configurato": True, "disponibile": False, "errore": smmesh.CONFIG_ILLEGGIBILE}
    assert calls == []


async def test_bench_does_not_start_with_the_bus_broken(monkeypatch):
    from smtrading import cli

    async def load(session):
        raise smmesh.ConfigIllegibile(smmesh.CONFIG_ILLEGGIBILE)

    class S:
        async def rollback(self):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(smmesh, "load", load)
    with pytest.raises(regista.BancoOccupato) as e:
        await cli._bus(lambda: S())
    assert smmesh.CONFIG_ILLEGGIBILE in str(e.value)


def test_health_section_with_the_bus_broken_is_attention():
    from smtrading.admin.system_health import BAD, WARN, smmesh_section

    sec = smmesh_section(types.SimpleNamespace(enabled=True, health_status="unknown", last_error=None),
                         has_key=False, errore=smmesh.CONFIG_ILLEGGIBILE)
    assert sec["status"] == WARN and sec["status"] != BAD
    assert sec["summary"] == smmesh.CONFIG_ILLEGGIBILE and "llama-swap" not in sec["summary"].replace("mai llama", "")
