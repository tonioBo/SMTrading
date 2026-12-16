"""The card for the podcast's voice B (`podcast.scheda`): the window of each edition, the turn through the bus (behind
the news, then a lease) or the regista, llama-swap unloaded once the card is held, and no card -> SchedaNonDisponibile
(the episode then goes to Kokoro). A FAKE node and llama-swap (httpx.MockTransport), a fake regista turn."""

import contextlib
import json
from datetime import UTC, datetime

import httpx
import pytest

from smtrading import smmesh
from smtrading.newsllm import regista
from smtrading.podcast import scheda
from smtrading.podcast.edizioni import ITA, USA

NODE = "http://nodo:8471"
SWAP = "http://swap:8091"
MESH = smmesh.Mesh(url=NODE, key="smk-voce-1234567890", node="DESKTOP-175KBOO")
WED_2235 = datetime(2026, 12, 9, 21, 35, tzinfo=UTC)  # 22:35 Rome


def _ts(h, m, day=9):
    return datetime(2026, 12, day, h - 1, m, tzinfo=UTC).timestamp()  # Rome = UTC+1 in December


def test_finestra_programma_lascia_spazio_a_kokoro():
    f = scheda.finestra(USA, WED_2235, "programma")
    assert f.voce_entro == _ts(22, 49)  # limite 22:55 - 6 min for Kokoro
    assert f.turno_entro == _ts(22, 43)  # and 6 min for VoxCPM2
    e = scheda.finestra(ITA, datetime(2026, 12, 9, 17, 2, tzinfo=UTC), "programma")
    assert e.voce_entro == _ts(19, 54) and e.turno_entro == _ts(19, 48)


def test_finestra_a_richiesta_da_ora():
    f = scheda.finestra(USA, WED_2235, "richiesta")
    assert f.voce_entro == WED_2235.timestamp() + 20 * 60
    assert f.turno_entro == WED_2235.timestamp() + 14 * 60


@pytest.fixture
def turni(monkeypatch):
    taken = []

    @contextlib.asynccontextmanager
    async def fake_turno(redis, lavoro, modello, *, scadenza=None):
        taken.append((lavoro, modello, scadenza))
        if modello == "rinuncia":
            raise regista.Rinuncia("scheda occupata da un altro modello")
        yield

    monkeypatch.setattr(regista, "turno", fake_turno)
    return taken


def _http(handler):
    calls: list[httpx.Request] = []

    def record(r):
        calls.append(r)
        return handler(r)

    return httpx.AsyncClient(transport=httpx.MockTransport(record)), calls


def _node(waiting=0, paused=False):
    return {"nodes": [{"id": "n-1", "name": "DESKTOP-175KBOO", "online": True, "paused": paused,
                       "cards": [{"card": "gpu0", "loaded": "gemma-4-12b-it", "running": 0, "waiting": waiting}]}]}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t
        self.sleeps = []

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def _paths(calls):
    return [f"{r.method} {r.url.path}" for r in calls]


async def test_regista_senza_bus(turni):
    http, calls = _http(lambda r: httpx.Response(200, text="OK"))
    async with scheda.turno_voce(http, object(), mesh=None, llm_url=SWAP, entro=2000, clock=Clock()) as via:
        assert via == "regista"
        assert _paths(calls) == ["GET /unload"] and calls[0].url.host == "swap"
    assert turni == [("voce_podcast", "voxcpm2", 2000)]


async def test_regista_rinuncia_niente_scheda(turni, monkeypatch):
    monkeypatch.setattr(scheda, "VOXCPM_MODELLO", "rinuncia")
    http, calls = _http(lambda r: httpx.Response(200))
    with pytest.raises(scheda.SchedaNonDisponibile, match="occupata"):
        async with scheda.turno_voce(http, object(), mesh=None, llm_url=SWAP, entro=2000, clock=Clock()):
            pytest.fail("no card")
    assert calls == []  # llama-swap untouched


async def test_troppo_tardi_niente_di_niente(turni):
    http, calls = _http(lambda r: httpx.Response(200))
    with pytest.raises(scheda.SchedaNonDisponibile, match="tardi"):
        async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=999, clock=Clock(1000)):
            pytest.fail("no card")
    assert calls == [] and turni == []


async def test_bus_aspetta_la_coda_poi_prenota(turni):
    waiting = [2, 1, 0, 0]  # the last read is the lease's own

    def handler(r):
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=_node(waiting.pop(0)))
        if r.url.path == "/smmesh/v1/leases" and r.method == "POST":
            assert json.loads(r.content) == {"node": "n-1", "minutes": 15}
            return httpx.Response(201, json={"id": "l-9", "until": "x"})
        return httpx.Response(200, text="OK")

    http, calls = _http(handler)
    clock = Clock()
    async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=2000, clock=clock,
                                 sleep=clock.sleep) as via:
        assert via == "smmesh"
        assert _paths(calls)[-1] == "GET /unload"
    assert clock.sleeps == [5.0, 5.0]  # behind the news: twice the queue was not empty
    assert _paths(calls) == ["GET /smmesh/v1/nodes"] * 3 + ["GET /smmesh/v1/nodes", "POST /smmesh/v1/leases",
                                                           "GET /unload", "DELETE /smmesh/v1/leases"]
    assert calls[0].headers["authorization"] == f"Bearer {MESH.key}"
    assert turni == []  # no regista turn when the bus holds the card


async def test_bus_coda_mai_vuota(turni):
    http, calls = _http(lambda r: httpx.Response(200, json=_node(3)))
    clock = Clock()
    with pytest.raises(scheda.SchedaNonDisponibile, match="non si è svuotata"):
        async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=1012, clock=clock,
                                     sleep=clock.sleep):
            pytest.fail("no card")
    assert "POST /smmesh/v1/leases" not in _paths(calls) and turni == []


async def test_bus_pc_in_pausa(turni):
    http, _ = _http(lambda r: httpx.Response(200, json=_node(0, paused=True)))
    with pytest.raises(scheda.SchedaNonDisponibile, match="pausa"):
        async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=2000, clock=Clock()):
            pytest.fail("no card")
    assert turni == []  # the PC paused by whoever uses it: never the regista around it


async def test_bus_prenotazione_rifiutata(turni):
    def handler(r):
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=_node(0))
        return httpx.Response(503, json={"error": {"code": "lease_timeout"}})

    http, calls = _http(handler)
    with pytest.raises(scheda.SchedaNonDisponibile, match="503"):
        async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=2000, clock=Clock()):
            pytest.fail("no card")
    assert "GET /unload" not in _paths(calls) and turni == []


async def test_bus_spento_torna_al_regista(turni):
    def handler(r):
        if r.url.host == "nodo":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, text="OK")

    http, calls = _http(handler)
    async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=2000, clock=Clock()) as via:
        assert via == "regista"
    assert turni == [("voce_podcast", "voxcpm2", 2000)] and _paths(calls)[-1] == "GET /unload"


async def test_unload_fallito_solo_registrato(turni):
    http, _ = _http(lambda r: httpx.Response(500))
    async with scheda.turno_voce(http, object(), mesh=None, llm_url=SWAP, entro=2000, clock=Clock()) as via:
        assert via == "regista"  # the voice service checks the free memory itself


async def test_errore_del_corpo_libera_la_prenotazione(turni):
    def handler(r):
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=_node(0))
        if r.method == "POST":
            return httpx.Response(201, json={"id": "l-9"})
        return httpx.Response(200, text="OK")

    http, calls = _http(handler)
    with pytest.raises(RuntimeError):
        async with scheda.turno_voce(http, object(), mesh=MESH, llm_url=SWAP, entro=2000, clock=Clock()):
            raise RuntimeError("voice failed")
    assert _paths(calls)[-1] == "DELETE /smmesh/v1/leases"


def test_lavoro_del_regista():
    spec = regista.lavoro_di("voce_podcast")
    assert spec.classe == "fondo" and spec.aspetta_banco and regista.rinuncia("voce_podcast") == 480
    assert smmesh.priorita("voce_podcast", scadenza=1100, now=1000) == ("fondo", 100)


async def test_servizio_any_failure_of_voice_b_is_a_note(monkeypatch):
    """`servizio._voce_scheda`: an unexpected error is not the episode's end (Kokoro reads it)."""
    from smtrading.podcast import servizio

    @contextlib.asynccontextmanager
    async def boom(*a, **k):
        raise KeyError("x")
        yield

    class S:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def no_mesh(_s):
        return None

    async def no_cfg(_s, _n):
        return {}

    monkeypatch.setattr(scheda, "turno_voce", boom)
    monkeypatch.setattr(smmesh, "load", no_mesh)
    monkeypatch.setattr(servizio, "get_connector_config", no_cfg)
    audio, nota = await servizio._voce_scheda(lambda: S(), None, None, "http://voce", USA, WED_2235, "richiesta",
                                              [], 1)
    assert audio is None and nota == "voce B non riuscita (KeyError)"
