"""SMMesh, the bus of the GPU (guide smbus/docs/smtrading.md): the node of the PC with a FAKE transport (never the
real node). Priorities of the regista's jobs, the node's state, the connector's test, the bench's lease."""

import asyncio
import contextlib
import json

import httpx
import pytest

from smtrading import smmesh
from smtrading.datasources.base import DATA_SOURCES, SourceError
from smtrading.newsllm import regista

KEY = "smk-segreta-1234567890"
MESH = smmesh.Mesh(url="http://nodo:8471", key=KEY, node="DESKTOP-175KBOO")
NODES = {"nodes": [
    {"id": "n-altro", "name": "portatile", "online": True, "cards": [{"card": "gpu0", "loaded": "x", "running": 9,
                                                                       "waiting": 9}]},
    {"id": "n-pc", "name": "DESKTOP-175KBOO", "online": True, "paused": False, "models": ["qwen3-4b-instruct-2507"],
     "cards": [{"card": "gpu0", "models": ["qwen3-4b-instruct-2507"], "loaded": "qwen3-4b-instruct-2507",
                "running": 1, "waiting": 3}], "lease": None}]}


def http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(("lavoro", "classe", "attesa"), [
    ("classificazione", "critica", 150), ("fonti_eu", "alta", 180), ("chat", "interattiva", 90),
    ("documenti", "normale", 900), ("conference_call", "normale", 900), ("prima_dei_conti", "normale", 900),
    ("umore", "normale", 900), ("riassunti", "fondo", 2400), ("recupero", "fondo", 2400),
    ("ripasso", "fondo", 2400), ("altro", "fondo", 2400), ("podcast", "fondo", 480),
    ("sconosciuto", "fondo", 2400), (regista.BANCO, "fondo", 2400)])
def test_priorita_table_of_the_guide(lavoro, classe, attesa):
    assert smmesh.priorita(lavoro) == (classe, attesa)


def test_every_regista_class_has_a_bus_class():
    assert set(smmesh.PRIORITA) == set(regista.CLASSI)
    assert set(smmesh.PRIORITA.values()) == {"critica", "alta", "interattiva", "normale", "fondo"}


def test_podcast_deadline_shortens_the_wait():
    assert smmesh.priorita("podcast", scadenza=1000.0, now=900.0) == ("fondo", 100)
    assert smmesh.priorita("podcast", scadenza=5000.0, now=900.0) == ("fondo", 480)
    assert smmesh.priorita("podcast", scadenza=900.4, now=900.0) == ("fondo", 0)


def test_headers_carry_the_key_priority_and_lease():
    h = MESH.headers("classificazione")
    assert h == {"Authorization": f"Bearer {KEY}", "X-Smmesh-Priority": "critica", "X-Smmesh-Max-Wait": "150"}
    leased = MESH.with_lease("l-1").headers(regista.BANCO)
    assert leased["X-Smmesh-Lease"] == "l-1"
    assert MESH.headers() == {"Authorization": f"Bearer {KEY}"}


def test_the_key_never_shows_in_repr():
    assert KEY not in repr(MESH) and KEY not in str(MESH)


def test_config_round_trip_and_off():
    assert smmesh.Mesh.of(MESH.as_config()) == MESH
    assert smmesh.Mesh.of(None) is None and smmesh.Mesh.of({}) is None
    assert smmesh.Mesh.of({"url": "http://x", "key": "", "node": "n"}) is None
    conn = smmesh.Mesh.of_connector({"project_key": " k ", "base_url": "http://h:1/", "node_name": ""})
    assert conn == smmesh.Mesh(url="http://h:1", key="k", node=smmesh.DEFAULT_NODE)
    assert smmesh.Mesh.of_connector({}) is None
    assert smmesh.Mesh.of_connector({"project_key": "k"}).url == "http://host.docker.internal:8471"


def test_error_code_of_the_node():
    r = httpx.Response(503, json={"error": {"code": "queue_timeout", "message": "busy"}})
    assert smmesh.error_code(r) == "queue_timeout"
    assert smmesh.error_code(httpx.Response(503, text="x")) is None
    assert smmesh.error_code(httpx.Response(503, json={"error": "no_node_available"})) == "no_node_available"


def test_no_node_available_is_a_pause_not_a_plain_error():
    r = httpx.Response(503, json={"error": {"code": "no_node_available", "message": "paused"}})
    err = smmesh.rejected(r)
    assert isinstance(err, smmesh.NessunNodo) and isinstance(err, smmesh.InAttesa)
    assert err.status == 503 and err.code == "no_node_available"
    assert isinstance(smmesh.failure(httpx.ConnectError("x")), smmesh.InAttesa)
    queue = smmesh.rejected(httpx.Response(503, json={"error": {"code": "queue_timeout"}}))
    assert not isinstance(queue, smmesh.InAttesa)
    assert smmesh.nessun_nodo("qwen3-14b") == "nessun nodo disponibile per qwen3-14b"


def test_model_downloading_is_a_pause_with_its_retry_after():
    """503 model_downloading (rules v2): no node has the model, the bus downloads it; a pause like
    no_node_available, asked again after Retry-After (the download's estimate, at least RETRY_AFTER_MIN_S)."""
    r = httpx.Response(503, headers={"Retry-After": "120"},
                       json={"error": {"code": "model_downloading", "message": "downloading"}})
    err = smmesh.rejected(r, modello="qwen3.5:4b")
    assert isinstance(err, smmesh.ModelloInScaricamento) and isinstance(err, smmesh.InAttesa)
    assert not isinstance(err, smmesh.NessunNodo)
    assert err.status == 503 and err.code == "model_downloading" and err.retry_after_s == 120.0
    assert str(err) == "SMMesh sta scaricando qwen3.5:4b"
    zero = smmesh.rejected(httpx.Response(503, headers={"Retry-After": "0"},
                                          json={"error": {"code": "model_downloading"}}))
    assert zero.retry_after_s == smmesh.RETRY_AFTER_MIN_S and str(zero) == "SMMesh sta scaricando il modello"
    assert smmesh.scaricando("qwen3-14b") == "SMMesh sta scaricando qwen3-14b"


def test_retry_after():
    assert smmesh.retry_after(httpx.Response(429, headers={"Retry-After": "7"})) == 7.0
    assert smmesh.retry_after(httpx.Response(429)) == smmesh.RETRY_AFTER_DEFAULT_S
    assert smmesh.retry_after(httpx.Response(429, headers={"Retry-After": "abc"})) == smmesh.RETRY_AFTER_DEFAULT_S
    # «Retry-After: 0» (or negative) never makes a loop of requests without a pause (review 16/12)
    assert smmesh.retry_after(httpx.Response(429, headers={"Retry-After": "0"})) == smmesh.RETRY_AFTER_MIN_S >= 1
    assert smmesh.retry_after(httpx.Response(429, headers={"Retry-After": "-5"})) == smmesh.RETRY_AFTER_MIN_S


async def test_nodo_reads_the_pc_by_name_with_the_key():
    seen = {}

    def handler(r):
        seen["url"], seen["auth"] = str(r.url), r.headers.get("authorization")
        return httpx.Response(200, json=NODES)

    async with http(handler) as h:
        node = await smmesh.nodo(h, MESH)
    assert node["id"] == "n-pc"
    assert seen == {"url": "http://nodo:8471/smmesh/v1/nodes", "auth": f"Bearer {KEY}"}
    assert smmesh.carico(node) == {"caricato": "qwen3-4b-instruct-2507", "in_corso": 1, "in_coda": 3}


async def test_nodo_missing_is_none_and_errors_are_typed():
    async with http(lambda r: httpx.Response(200, json={"nodes": []})) as h:
        assert await smmesh.nodo(h, MESH) is None

    def refused(r):
        raise httpx.ConnectError("refused")

    async with http(refused) as h:
        with pytest.raises(smmesh.NodoSpento):
            await smmesh.nodo(h, MESH)

    def slow_connect(r):
        raise httpx.ConnectTimeout("t")

    async with http(slow_connect) as h:
        with pytest.raises(smmesh.NodoSpento):
            await smmesh.nodo(h, MESH)

    async with http(lambda r: httpx.Response(401, json={"error": {"code": "unauthorized"}})) as h:
        with pytest.raises(smmesh.ChiaveRifiutata) as e:
            await smmesh.nodo(h, MESH)
    assert e.value.status == 401 and KEY not in str(e.value)

    def read_timeout(r):
        raise httpx.ReadTimeout("t")

    async with http(read_timeout) as h:  # the node answered the connection: never «spento»
        with pytest.raises(smmesh.MeshError) as e:
            await smmesh.nodo(h, MESH)
    assert not isinstance(e.value, smmesh.NodoSpento)


def test_carico_asleep_and_two_cards():
    asleep = {"cards": [{"loaded": "", "running": 0, "waiting": 0}]}
    assert smmesh.carico(asleep) == {"caricato": None, "in_corso": 0, "in_coda": 0}
    two = {"cards": [{"loaded": "", "running": 0, "waiting": 1}, {"loaded": "m", "running": 2, "waiting": 0}]}
    assert smmesh.carico(two) == {"caricato": "m", "in_corso": 2, "in_coda": 1}
    assert smmesh.carico({}) == {"caricato": None, "in_corso": None, "in_coda": None}


# -- the connector «SMMesh (bus della scheda)» -------------------------------------------------------------------

def test_connector_registered():
    cls = DATA_SOURCES["smmesh"]
    assert cls is smmesh.SmmeshConnector
    assert cls.config_fields == ("project_key",)
    assert cls.optional_config_fields == ("base_url", "node_name")


async def test_connector_health_ok_and_node_missing():
    async with http(lambda r: httpx.Response(200, json=NODES)) as h:
        src = smmesh.SmmeshConnector({"project_key": KEY}, h)
        await src.health_check()
        assert src.outcome == (True, None)
    async with http(lambda r: httpx.Response(200, json={"nodes": []})) as h:
        src = smmesh.SmmeshConnector({"project_key": KEY}, h)
        with pytest.raises(SourceError) as e:
            await src.health_check()
    assert "DESKTOP-175KBOO" in str(e.value)


@pytest.mark.parametrize("status", [401, 403])
async def test_connector_health_wrong_key(status):
    async with http(lambda r: httpx.Response(status)) as h:
        src = smmesh.SmmeshConnector({"project_key": KEY}, h)
        with pytest.raises(SourceError) as e:
            await src.health_check()
    assert "chiave" in str(e.value) and KEY not in str(e.value) and src.outcome[0] is False


async def test_connector_health_node_off():
    def refused(r):
        raise httpx.ConnectError("refused")

    async with http(refused) as h:
        src = smmesh.SmmeshConnector({"project_key": KEY}, h)
        with pytest.raises(SourceError) as e:
            await src.health_check()
    assert "spento" in str(e.value) and "nodo:8471" not in str(e.value)


# -- the bench's lease ---------------------------------------------------------------------------------------------

async def test_prenotazione_creates_extends_and_deletes():
    calls = []

    def handler(r):
        body = json.loads(r.content) if r.content else None
        calls.append((r.method, r.url.path, body, r.headers.get("authorization")))
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=NODES)
        if r.method == "POST":
            return httpx.Response(201, json={"id": "l-9", "until": "2026-12-16T20:00:00Z"})
        if r.method == "PATCH":
            return httpx.Response(200, json={"id": "l-9"})
        return httpx.Response(204)

    async with http(handler) as h, smmesh.prenotazione(h, MESH, minuti=60, rinnova_s=0.01) as leased:
        assert leased.lease == "l-9" and leased.key == KEY
        await asyncio.sleep(0.05)
    methods = [c[0] for c in calls]
    assert methods[:2] == ["GET", "POST"] and methods[-1] == "DELETE" and "PATCH" in methods
    assert calls[1][2] == {"node": "n-pc", "minutes": 60}
    assert next(c for c in calls if c[0] == "PATCH")[2] == {"node": "n-pc", "id": "l-9", "minutes": 60}
    assert calls[-1][2] == {"node": "n-pc", "id": "l-9"}
    assert all(c[3] == f"Bearer {KEY}" for c in calls)


async def test_prenotazione_deleted_on_error_too():
    calls = []

    def handler(r):
        calls.append(r.method)
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=NODES)
        if r.method == "POST":
            return httpx.Response(201, json={"id": "l-1"})
        return httpx.Response(204)

    async with http(handler) as h:
        with pytest.raises(RuntimeError):
            async with smmesh.prenotazione(h, MESH):
                raise RuntimeError("bench failed")
    assert calls[-1] == "DELETE"


async def test_prenotazione_refused():
    def handler(r):
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=NODES)
        return httpx.Response(503, json={"error": {"code": "lease_timeout", "message": "busy"}})

    async with http(handler) as h:
        with pytest.raises(smmesh.MeshError) as e:
            async with smmesh.prenotazione(h, MESH):
                pass
    assert "lease_timeout" in str(e.value)


async def test_prenotazione_node_off_is_nodo_spento():
    def refused(r):
        raise httpx.ConnectError("refused")

    async with http(refused) as h:
        with pytest.raises(smmesh.NodoSpento):
            async with smmesh.prenotazione(h, MESH):
                pass


@pytest.fixture
def regista_banco(monkeypatch):
    taken = []

    @contextlib.asynccontextmanager
    async def fake(redis, chi, **kw):
        taken.append(chi)
        yield

    monkeypatch.setattr(regista, "banco_esclusivo", fake)
    return taken


def lease_node(r):
    if r.url.path == "/smmesh/v1/nodes":
        return httpx.Response(200, json=NODES)
    if r.method == "POST":
        return httpx.Response(201, json={"id": "l-5"})
    return httpx.Response(204)


async def test_banco_with_the_bus_holds_the_node_not_the_regista(regista_banco):
    async with http(lease_node) as h, smmesh.banco(object(), h, MESH, "modelli-valuta") as leased:
        assert leased.lease == "l-5"
    assert regista_banco == []


async def test_banco_without_the_bus_uses_the_regista(regista_banco):
    async with (
        http(lambda r: pytest.fail("no request without the bus")) as h,
        smmesh.banco(object(), h, None, "a") as leased,
    ):
        assert leased is None
    assert regista_banco == ["a"]


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
async def test_banco_node_off_does_not_start_never_the_regista(regista_banco, error):
    """16/12 23:05: with the bus on, never the regista and llama-swap by itself: the bench does not start."""
    def refused(r):
        raise error("off")

    async with http(refused) as h:
        with pytest.raises(regista.BancoOccupato) as e:
            async with smmesh.banco(object(), h, MESH, "b"):
                pytest.fail("the bench body never runs")
    assert regista_banco == []
    assert smmesh.NODO_NON_RAGGIUNGIBILE in str(e.value) and KEY not in str(e.value)


async def test_banco_refused_is_banco_occupato(regista_banco):
    def handler(r):
        if r.url.path == "/smmesh/v1/nodes":
            return httpx.Response(200, json=NODES)
        return httpx.Response(503, json={"error": {"code": "lease_timeout"}})

    async with http(handler) as h:
        with pytest.raises(regista.BancoOccupato):
            async with smmesh.banco(object(), h, MESH, "x"):
                pass
    assert regista_banco == []


async def test_banco_body_error_is_not_swallowed(regista_banco):
    async with http(lease_node) as h:
        with pytest.raises(smmesh.NodoSpento):
            async with smmesh.banco(object(), h, MESH, "x"):
                raise smmesh.NodoSpento("mid-bench")
    assert regista_banco == []
