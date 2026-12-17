"""The podcast's voice B through the bus SMMesh (`podcast.scheda`, contract SMMesh 0.5.0 of 17/12): the window of each
edition, ONE request `POST /v1/audio/speech` with the project's key and a background priority, no lease, no regista,
no llama-swap; the bus's ETA (GET /smmesh/v1/eta before, X-Smmesh-Eta on the answer) recorded, never a deadline; any
failure -> VoceBNonDisponibile (no other voice: Matteo 17/12). A FAKE bus (httpx.MockTransport), never the real one."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from smtrading import smmesh
from smtrading.podcast import scheda
from smtrading.podcast.edizioni import ITA, USA

NODE = "http://nodo:8471"
KEY = "smk-voce-1234567890"
MESH = smmesh.Mesh(url=NODE, key=KEY, node="DESKTOP-175KBOO")
WED_2235 = datetime(2026, 12, 9, 21, 35, tzinfo=UTC)  # 22:35 Rome
SEGMENTI = [{"tipo": "apertura", "testo": "Benvenuti."}, {"tipo": "conti", "testo": ""},
            {"tipo": "chiusura", "testo": "Alla prossima."}]
WAV = b"RIFF" + b"\x00" * 400
F = scheda.Finestra(turno_entro=1600.0, voce_entro=1960.0)


def _ts(h, m, day=9):
    return datetime(2026, 12, day, h - 1, m, tzinfo=UTC).timestamp()  # Rome = UTC+1 in December


def test_finestra_programma_lascia_il_margine():
    f = scheda.finestra(USA, WED_2235, "programma")
    assert f.voce_entro == _ts(22, 49)  # limite 22:55 - 6 min
    assert f.turno_entro == _ts(22, 43)  # and 6 min for VoxCPM2
    e = scheda.finestra(ITA, datetime(2026, 12, 9, 17, 2, tzinfo=UTC), "programma")
    assert e.voce_entro == _ts(19, 54) and e.turno_entro == _ts(19, 48)


def test_finestra_a_richiesta_da_ora():
    f = scheda.finestra(USA, WED_2235, "richiesta")
    assert f.voce_entro == WED_2235.timestamp() + 20 * 60
    assert f.turno_entro == WED_2235.timestamp() + 14 * 60


def test_corpo_openai_con_la_puntata():
    body = scheda.corpo("usa", SEGMENTI, 20261209)
    assert body == {"model": "voxcpm2", "input": "Benvenuti.\n\nAlla prossima.", "voice": "b",
                    "response_format": "wav", "edizione": "usa", "seed": 20261209, "segmenti": SEGMENTI}


def _bus(speech, eta=None):
    """A fake bus: GET /smmesh/v1/eta -> `eta` (a Response, an exception, or None = 200 eta_s 240), POST
    /v1/audio/speech -> `speech` (a Response or an exception). Returns (client, requests seen)."""
    calls: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(r)
        if r.url.path == "/smmesh/v1/eta":
            what = eta if eta is not None else httpx.Response(200, json={"model": "voxcpm2", "eta_s": 240,
                                                                         "node": "DESKTOP-175KBOO"})
        elif r.url.path == "/v1/audio/speech":
            what = speech
        else:
            pytest.fail(f"unexpected call {r.method} {r.url.path}")
        if isinstance(what, Exception):
            raise what
        return what

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), calls


def _ok(**headers):
    return httpx.Response(200, content=WAV, headers={"content-type": "audio/wav", **headers})


async def test_una_richiesta_al_bus_con_chiave_e_priorita_di_fondo():
    http, calls = _bus(_ok(**{"x-segmenti-secondi": '{"apertura": 3.5}', "X-Smmesh-Eta": "300",
                              "X-Smmesh-Node": "DESKTOP-175KBOO"}))
    b = await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1000.0)
    assert b.wav == WAV and b.segmenti_s == {"apertura": 3.5}
    assert b.eta_s == 240 and b.eta_risposta_s == 300
    assert b.nodo == "DESKTOP-175KBOO"
    assert [f"{r.method} {r.url.path}" for r in calls] == ["GET /smmesh/v1/eta", "POST /v1/audio/speech"]
    stima, post = calls
    assert dict(stima.url.params) == {"model": "voxcpm2", "route": "/v1/audio/speech"}
    assert str(post.url) == f"{NODE}/v1/audio/speech"
    for r in calls:
        assert r.headers["authorization"] == f"Bearer {KEY}"
        # the podcast's class (fondo, behind the news); the queue's wait ends at turno_entro (600 s here, cut to the
        # job's 480 s)
        assert r.headers["x-smmesh-priority"] == "fondo" and r.headers["x-smmesh-max-wait"] == "480"
        assert "x-smmesh-lease" not in r.headers  # no lease
    assert json.loads(post.content) == scheda.corpo("usa", SEGMENTI, 7)


async def test_attesa_in_coda_fino_al_turno():
    http, calls = _bus(_ok())
    await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1500.0)
    assert calls[-1].headers["x-smmesh-max-wait"] == "100"  # turno_entro 1600 - now 1500


async def test_eta_che_fallisce_non_ferma_la_richiesta():
    for eta in (httpx.ConnectError("refused"), httpx.Response(503, json={"error": {"code": "no_node_available"}}),
                httpx.Response(404, json={"error": {"code": "model_not_found"}}),
                httpx.Response(200, json={"eta_s": "boh"})):
        http, calls = _bus(_ok(), eta=eta)
        b = await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1000.0)
        assert b.eta_s is None and b.eta_risposta_s is None
        assert calls[-1].url.path == "/v1/audio/speech"


async def test_troppo_tardi_nessuna_chiamata():
    http, calls = _bus(_ok())
    with pytest.raises(scheda.TroppoTardi, match="tardi"):
        await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1600.0)
    assert calls == []


@pytest.mark.parametrize("risposta, testo", [
    (httpx.Response(503, json={"error": {"code": "vram_insufficient", "message": "scheda con 3.0 GB liberi"}}),
     "HTTP 503 vram_insufficient"),
    (httpx.Response(503, json={"error": {"code": "queue_timeout"}}), "queue_timeout"),
    (httpx.Response(401, json={"error": {"code": "unauthorized"}}), "chiave"),
    (httpx.ConnectError("refused"), "nodo spento"),
    (httpx.ReadTimeout("slow"), "interrotta"),
    (httpx.Response(200, json={"ok": True}), "senza audio WAV"),
])
async def test_ogni_errore_del_bus_e_voce_b_non_disponibile(risposta, testo):
    http, _ = _bus(risposta)
    with pytest.raises(scheda.VoceBNonDisponibile, match=testo) as e:
        await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1000.0)
    assert e.value.eta_s == 240  # the estimate asked before, for the alert
    assert KEY not in str(e.value) and NODE not in str(e.value)
    assert not isinstance(e.value, scheda.TroppoTardi)


def test_eta_e_in_coda():
    assert scheda.eta_di(httpx.Response(200, headers={"X-Smmesh-Eta": "125"})) == 125
    assert scheda.eta_di(httpx.Response(200)) is None
    assert scheda.eta_di(httpx.Response(200, headers={"X-Smmesh-Eta": "-3"})) is None
    assert scheda.in_coda(125) == "in coda, pronta tra ~3 min"
    assert scheda.in_coda(10) == "in coda, pronta tra ~1 min"
    assert scheda.in_coda(None) == ""


def test_lavoro_della_priorita():
    assert smmesh.priorita(scheda.LAVORO, scadenza=1100, now=1000) == ("fondo", 100)


class _S:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


async def test_servizio_bus_spento_niente_kokoro(monkeypatch):
    """`servizio._voce_b`: the connector off -> no audio and the reason (Kokoro is never called)."""
    from smtrading.podcast import servizio

    async def no_mesh(_s):
        return None

    monkeypatch.setattr(smmesh, "load", no_mesh)
    monkeypatch.setattr(servizio.voce, "episodio", lambda *a, **k: pytest.fail("no Kokoro with the voice B on"))
    b = await servizio._voce_b(lambda: _S(), None, "http://voce", USA, WED_2235, "richiesta", [], 1)
    assert b.audio is None and "spento" in b.nota


async def test_servizio_errore_imprevisto_e_una_nota(monkeypatch):
    from smtrading.podcast import servizio

    async def mesh(_s):
        return MESH

    async def boom(*a, **k):
        raise KeyError("x")

    monkeypatch.setattr(smmesh, "load", mesh)
    monkeypatch.setattr(scheda, "leggi", boom)
    b = await servizio._voce_b(lambda: _S(), None, "http://voce", USA, WED_2235, "richiesta", [], 1)
    assert b.audio is None and b.nota == "voce B non riuscita (KeyError)"


def test_avviso_chiaro():
    from smtrading.podcast import servizio

    t = servizio._avviso_b(USA, datetime(2026, 12, 9).date(), "SMMesh: HTTP 503 queue_timeout", 600, True)
    assert "Wall Street del 09/12" in t and "HTTP 503 queue_timeout" in t and "pronta tra ~10 min" in t
    assert "Nessun ripiego" in t and "riassunto scritto" in t


async def test_lettura_almeno_15_minuti():
    """Matteo 17/12 + SMMesh 16/12: a read timeout under 15 min cuts a long answer; the podcast (class «fondo») reads
    at least smmesh.LETTURA_LUNGA_S even when its window is shorter (the episode started before the limite is sent
    whenever it comes)."""
    seen: list[dict] = []

    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/v1/audio/speech":
            seen.append(r.extensions["timeout"])
            return _ok()
        return httpx.Response(200, json={"eta_s": 60})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1500.0)  # 460 s left in the window
    assert seen[0]["read"] >= smmesh.LETTURA_LUNGA_S == 900.0
    assert seen[0]["connect"] == smmesh.CONNECT_TIMEOUT_S


@pytest.mark.parametrize("errore, causa", [
    (httpx.ConnectError("refused"), smmesh.NodoSpento),
    (httpx.Response(503, json={"error": {"code": "no_node_available"}}), smmesh.NessunNodo),
    (httpx.Response(401, json={"error": {"code": "unauthorized"}}), smmesh.ChiaveRifiutata),
])
async def test_causa_del_bus_nell_errore(errore, causa):
    http, _ = _bus(errore)
    with pytest.raises(scheda.VoceBNonDisponibile) as e:
        await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1000.0)
    assert isinstance(e.value.causa, causa)


@pytest.mark.parametrize("causa, salute", [
    (smmesh.NodoSpento("x"), smmesh.NODO_NON_RAGGIUNGIBILE),
    (smmesh.NessunNodo("x"), smmesh.nessun_nodo("voxcpm2")),
    (None, "SMMesh: voce B del podcast non riuscita (SMMesh: HTTP 503 queue_timeout)"),
])
async def test_salute_del_bus_come_in_main(monkeypatch, causa, salute):
    """The bus's health written by the voice B uses main's words for a pause (node not reachable, no node)."""
    from smtrading.podcast import servizio

    async def mesh(_s):
        return MESH

    async def ko(*a, **k):
        raise scheda.VoceBNonDisponibile("SMMesh: HTTP 503 queue_timeout", causa=causa)

    scritte: list = []

    async def segna(_sm, ok, nota):
        scritte.append((ok, nota))

    monkeypatch.setattr(smmesh, "load", mesh)
    monkeypatch.setattr(scheda, "leggi", ko)
    monkeypatch.setattr(servizio, "_segna_bus", segna)
    b = await servizio._voce_b(lambda: _S(), None, "http://voce", USA, WED_2235, "richiesta", [], 1)
    assert b.audio is None and b.nota == "SMMesh: HTTP 503 queue_timeout"
    assert scritte == [(False, salute)]


async def test_modello_in_scaricamento_con_il_nome_voxcpm2():
    """main 17/12 (rules v2): 503 model_downloading is a pause named after the model being downloaded."""
    http, _ = _bus(httpx.Response(503, json={"error": {"code": "model_downloading"}}, headers={"Retry-After": "120"}))
    with pytest.raises(scheda.VoceBNonDisponibile, match="SMMesh sta scaricando voxcpm2") as e:
        await scheda.leggi(http, MESH, "usa", SEGMENTI, 7, F, clock=lambda: 1000.0)
    assert isinstance(e.value.causa, smmesh.ModelloInScaricamento)


async def test_salute_del_bus_modello_in_scaricamento(monkeypatch):
    from smtrading.podcast import servizio

    async def mesh(_s):
        return MESH

    async def ko(*a, **k):
        raise scheda.VoceBNonDisponibile("SMMesh sta scaricando voxcpm2",
                                         causa=smmesh.ModelloInScaricamento("SMMesh sta scaricando voxcpm2"))

    scritte: list = []

    async def segna(_sm, ok, nota):
        scritte.append((ok, nota))

    monkeypatch.setattr(smmesh, "load", mesh)
    monkeypatch.setattr(scheda, "leggi", ko)
    monkeypatch.setattr(servizio, "_segna_bus", segna)
    await servizio._voce_b(lambda: _S(), None, "http://voce", USA, WED_2235, "richiesta", [], 1)
    assert scritte == [(False, smmesh.scaricando("voxcpm2"))]


async def test_servizio_bus_acceso_con_impostazioni_illeggibili(monkeypatch):
    """main 17/12 (M1): the connector on with settings not usable -> no audio, the reason in the note, no crash."""
    from smtrading.podcast import servizio

    async def illeggibile(_s):
        raise smmesh.ConfigIllegibile("SMMesh: impostazioni del connettore illeggibili")

    monkeypatch.setattr(smmesh, "load", illeggibile)
    monkeypatch.setattr(scheda, "leggi", lambda *a, **k: pytest.fail("nothing sent with the settings unusable"))
    b = await servizio._voce_b(lambda: _S(), None, "http://voce", USA, WED_2235, "richiesta", [], 1)
    assert b.audio is None and "illeggibili" in b.nota
