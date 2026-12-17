"""SMMesh rules v3-v4 (smbus `docs/collegare-un-progetto.md`, «Se il nodo non risponde: un altro nodo», 17/12): the
starting addresses of the connector, the list of nodes pushed by `GET /smmesh/v1/directory?watch=1` (kept in Redis by
the worker), a request sent to the first node that answers, another node ONLY when the node does not answer (refused,
no connection within 10 s, a node fallen mid-request: sent again once), never on an answer of the bus (503, 429…);
no fallback. 422 `model_too_large`: not asked again, a clear error. FAKE nodes only (httpx MockTransport)."""

import asyncio
import json
import time

import httpx
import pytest

from smtrading import smmesh

KEY = "smk-segreta-0987654321"
A, B, C = "http://a:8471", "http://b:8471", "http://c:8471"
MESH = smmesh.Mesh(url=A, key=KEY, node="DESKTOP-175KBOO", partenza=(B,))


def http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def host(r: httpx.Request) -> str:
    return f"{r.url.scheme}://{r.url.host}:{r.url.port}"


class Nodes:
    """Fake nodes by address: a callable answers, an exception class is raised (the node does not answer)."""

    def __init__(self, **by_host):
        self.by_host = {f"http://{k}:8471": v for k, v in by_host.items()}
        self.calls: list[str] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.calls.append(host(r))
        what = self.by_host.get(host(r))
        if what is None:
            raise httpx.ConnectError("refused")
        if isinstance(what, type) and issubclass(what, Exception):
            raise what("giù")
        return what(r)


def ok(r):
    return httpx.Response(200, json={"ok": True}, headers={"X-Smmesh-Node": "nodo-" + r.url.host})


# -- the configuration: one or more starting addresses ---------------------------------------------------------------

def test_old_config_with_one_address_still_works():
    m = smmesh.Mesh.of_connector({"project_key": "k", "base_url": "http://h:1/"})
    assert m.url == "http://h:1" and m.partenza == () and m.indirizzi == ("http://h:1",)
    assert smmesh.Mesh.of_connector({"project_key": "k"}).indirizzi == (smmesh.DEFAULT_URL,)


def test_several_starting_addresses_comma_space_or_newline():
    m = smmesh.Mesh.of_connector({"project_key": "k", "base_url": " http://h:1/, http://v:2\nhttp://w:3  http://h:1"})
    assert m.url == "http://h:1" and m.partenza == ("http://v:2", "http://w:3")
    assert m.indirizzi == ("http://h:1", "http://v:2", "http://w:3")


def test_the_starting_addresses_first_then_the_list_of_nodes_without_repeats():
    """Decision 17/12 (the PC's node first when it is back): the starting addresses (the PC's node) are tried
    before the list pushed by the bus, so that after a restart of the PC the requests go back to it."""
    m = MESH.con_elenco([C, B])
    assert m.indirizzi == (A, B, C)
    assert smmesh.Mesh.of(m.as_config()) == m  # through the LocalLlm config
    assert m.with_lease("l-1").indirizzi == (A, B, C)
    assert KEY not in repr(m)


async def test_requests_go_back_to_the_pc_node_when_it_is_back():
    """The list kept was received from Luca's node while the PC's node was off (Luca first): the PC's node is back,
    the request goes to it, not to Luca."""
    luca = "http://192.168.60.146:8471"
    mesh = smmesh.Mesh(url=A, key=KEY, node="DESKTOP-175KBOO").con_elenco([luca, "http://192.168.30.7:8471"])
    nodes = Nodes(a=ok, **{"192.168.60.146": ok})
    async with http(nodes) as h:
        r = await smmesh.invia(h, mesh, "GET", "/v1/models", headers=mesh.headers(), timeout=3.0)
    assert r.headers["X-Smmesh-Node"] == "nodo-a" and nodes.calls == [A]


# -- a request: the first node that answers ------------------------------------------------------------------------

async def test_first_address_refused_goes_to_the_second():
    nodes = Nodes(b=ok)
    async with http(nodes) as h:
        r = await smmesh.invia(h, MESH, "POST", "/v1/chat/completions", json={"x": 1}, headers=MESH.headers(),
                               timeout=5.0)
    assert r.status_code == 200 and r.headers["X-Smmesh-Node"] == "nodo-b"
    assert nodes.calls == [A, B]


async def test_connect_timeout_goes_to_the_next_and_the_connect_wait_is_ten_seconds():
    seen = {}

    def b(r):
        seen["connect"] = r.extensions["timeout"]["connect"]
        return ok(r)

    nodes = Nodes(a=httpx.ConnectTimeout, b=b)
    async with http(nodes) as h:
        r = await smmesh.invia(h, MESH, "GET", "/v1/models", headers=MESH.headers(), timeout=3.0)
    assert r.status_code == 200 and nodes.calls == [A, B]
    assert smmesh.CONNECT_TIMEOUT_S == 10.0 and seen["connect"] == 10.0


@pytest.mark.parametrize(("status", "code"), [(503, "no_node_available"), (503, "queue_timeout"),
                                              (503, "model_downloading"), (429, None), (500, None), (401, None)])
async def test_an_answer_of_the_bus_never_changes_node(status, code):
    nodes = Nodes(a=lambda r: httpx.Response(status, json={"error": {"code": code}}), b=ok)
    async with http(nodes) as h:
        r = await smmesh.invia(h, MESH, "POST", "/v1/chat/completions", headers=MESH.headers(), timeout=5.0)
    assert r.status_code == status and nodes.calls == [A]


@pytest.mark.parametrize("caduta", [httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError])
async def test_a_node_fallen_mid_request_is_sent_again_once_to_the_next(caduta):
    nodes = Nodes(a=caduta, b=ok)
    async with http(nodes) as h:
        r = await smmesh.invia(h, MESH, "POST", "/v1/audio/speech", json={"input": "x"}, headers=MESH.headers(),
                               timeout=5.0)
    assert r.status_code == 200 and nodes.calls == [A, B]


async def test_sent_again_only_once():
    nodes = Nodes(a=httpx.RemoteProtocolError, b=httpx.ReadError, c=ok)
    async with http(nodes) as h:
        with pytest.raises(smmesh.MeshError) as e:
            await smmesh.invia(h, MESH.con_elenco([A, B, C]), "POST", "/v1/chat/completions",
                               headers=MESH.headers(), timeout=5.0)
    assert nodes.calls == [A, B]  # never a third time
    assert not isinstance(e.value, smmesh.InAttesa) and "interrotta" in str(e.value)


async def test_the_resend_skips_nodes_that_do_not_answer():
    nodes = Nodes(a=httpx.RemoteProtocolError, c=ok)  # b refuses: not a send
    async with http(nodes) as h:
        r = await smmesh.invia(h, MESH.con_elenco([A, B, C]), "POST", "/x", headers=MESH.headers(), timeout=5.0)
    assert r.status_code == 200 and nodes.calls == [A, B, C]


async def test_a_read_timeout_is_not_a_fallen_node():
    nodes = Nodes(a=httpx.ReadTimeout, b=ok)
    async with http(nodes) as h:
        with pytest.raises(smmesh.MeshError) as e:
            await smmesh.invia(h, MESH, "POST", "/x", headers=MESH.headers(), timeout=5.0)
    assert nodes.calls == [A] and not isinstance(e.value, smmesh.InAttesa)


async def test_no_node_answers_is_nodo_spento_never_a_fallback():
    nodes = Nodes()
    async with http(nodes) as h:
        with pytest.raises(smmesh.NodoSpento) as e:
            await smmesh.invia(h, MESH.con_elenco([C]), "GET", "/v1/models", headers=MESH.headers(), timeout=3.0)
    assert nodes.calls == [A, B, C]  # the starting addresses first (decision 17/12)
    assert "nessun nodo SMMesh risponde" in str(e.value) and "a:8471" not in str(e.value)


async def test_nodi_and_prenotazione_go_through_the_next_node_too():
    body = {"nodes": [{"id": "n-pc", "name": "DESKTOP-175KBOO", "version": "0.6.0", "online": True}]}
    nodes = Nodes(b=lambda r: httpx.Response(200, json=body))
    async with http(nodes) as h:
        n = await smmesh.nodo(h, MESH)
    assert n["version"] == "0.6.0" and nodes.calls == [A, B]


# -- 422 model_too_large (rules v3) -------------------------------------------------------------------------------

MSG_422 = "il modello qwen9-900b (600 GB) non sta su nessuna scheda del bus: la più grande ha 24 GB"


def test_model_too_large_is_a_clear_error_not_a_pause_with_the_node_message_as_it_is():
    r = httpx.Response(422, json={"error": {"code": "model_too_large", "message": MSG_422}})
    err = smmesh.rejected(r, modello="qwen9-900b")
    assert isinstance(err, smmesh.ModelloTroppoGrande) and not isinstance(err, smmesh.InAttesa)
    assert str(err) == MSG_422  # SMMesh 17/12: the node's Italian message, shown as it is
    assert err.status == 422 and err.code == "model_too_large"


def test_model_too_large_without_a_message_names_the_model():
    r = httpx.Response(422, json={"error": {"code": "model_too_large"}})
    assert str(smmesh.rejected(r, modello="qwen9-900b")) == "il modello qwen9-900b non sta su nessuna scheda del bus"
    assert smmesh.troppo_grande("x") == "il modello x non sta su nessuna scheda del bus"


# -- the list of nodes, pushed by the node and kept in Redis ------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.data: dict[str, bytes] = {}
        self.ttl: dict[str, int] = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value.encode() if isinstance(value, str) else value
        self.ttl[key] = ex


class Stream(httpx.AsyncByteStream):
    """A directory stream: its chunks, then the end (or `rompi`, the stream cut)."""

    def __init__(self, chunks, rompi=None, attesa=None):
        self.chunks, self.rompi, self.attesa = chunks, rompi, attesa

    async def __aiter__(self):
        for c in self.chunks:
            yield c.encode()
        if self.attesa is not None:
            await self.attesa.wait()
        if self.rompi is not None:
            raise self.rompi("caduto")


def elenco(*nodes):
    return "data: " + json.dumps({"nodes": [{"id": i, "name": n, "urls": u} for i, n, u in nodes]}) + "\n\n"


PC = ("n-pc", "Matteo - Fisso", ["http://192.168.30.7:8471"])
LUCA = ("n-luca", "Luca - Fisso", ["http://192.168.30.8:8471"])


def directory(*streams):
    """A node answering the directory: one stream per opening, in order."""
    left = list(streams)

    def handler(r):
        assert r.url.path == "/smmesh/v1/directory" and r.url.params.get("watch") == "1"
        assert r.headers["Authorization"] == f"Bearer {KEY}"
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=left.pop(0))
    return handler


async def test_the_list_is_kept_with_the_address_used_for_the_node_connected_to():
    redis = FakeRedis()
    nodes = Nodes(a=directory(Stream([": ancora qui\n\n", elenco(PC, LUCA), ": ancora qui\n\n"], httpx.ReadError)))
    seguito = smmesh.ElencoNodi(None, redis, None)
    async with http(nodes) as h:
        seguito.http = h
        assert await seguito.segui(MESH) is True  # the stream ran, then was cut
    salvato = json.loads(redis.data[smmesh.ELENCO_KEY])
    assert salvato["urls"] == [A, "http://192.168.30.7:8471", "http://192.168.30.8:8471"]
    assert [n["name"] for n in salvato["nodi"]] == ["Matteo - Fisso", "Luca - Fisso"]
    assert redis.ttl[smmesh.ELENCO_KEY] == smmesh.ELENCO_TTL_S >= 30 * 86400  # kept long: where to go, PC off
    smmesh.install(redis)
    try:
        assert await smmesh.elenco_salvato() == [A, "http://192.168.30.7:8471", "http://192.168.30.8:8471"]
    finally:
        smmesh.install(None)


async def test_only_the_newest_list_is_kept_a_revoked_node_disappears():
    """Decision 17/12 (the rule: «tiene l'elenco più recente ricevuto, più gli indirizzi di partenza, in coda»): a
    node gone from the newest list (revoked, switched off) is no longer an address: never the key nor a text to it."""
    redis = FakeRedis()
    nodes = Nodes(a=directory(Stream([elenco(PC, LUCA), elenco(PC)])))
    seguito = smmesh.ElencoNodi(None, redis, None)
    async with http(nodes) as h:
        seguito.http = h
        await seguito.segui(MESH)
    salvato = json.loads(redis.data[smmesh.ELENCO_KEY])
    assert salvato["urls"] == [A, "http://192.168.30.7:8471"]
    assert "noti" not in salvato and "http://192.168.30.8:8471" not in json.dumps(salvato)
    smmesh.install(redis)
    try:
        assert await smmesh.elenco_salvato() == [A, "http://192.168.30.7:8471"]
    finally:
        smmesh.install(None)


async def test_addresses_seen_in_older_lists_are_not_used(monkeypatch):
    """A list saved by the version before (with `noti`, the addresses seen in 30 days): only its newest `urls`."""
    redis = FakeRedis()
    redis.data[smmesh.ELENCO_KEY] = json.dumps({"urls": [A], "noti": {B: 1.0e12, C: 1.0e12}}).encode()
    smmesh.install(redis)
    try:
        assert await smmesh.elenco_salvato() == [A]
        assert MESH.con_elenco(await smmesh.elenco_salvato()).indirizzi == (A, B)  # B: a starting address
    finally:
        smmesh.install(None)


async def test_the_stream_is_reopened_on_the_first_node_that_answers():
    redis = FakeRedis()
    first = directory(Stream([elenco(("n-a", "A", [A]), ("n-b", "B", [B]))], httpx.RemoteProtocolError))
    nodes = Nodes(a=first, b=directory(Stream([elenco(("n-b", "B", [B]))])))
    seguito = smmesh.ElencoNodi(None, redis, None)
    async with http(nodes) as h:
        seguito.http = h
        await seguito.segui(MESH)
        nodes.by_host.pop(A)  # node A falls: its stream was cut; reopened from the list kept
        smmesh.install(redis)
        try:
            mesh = MESH.con_elenco(await smmesh.elenco_salvato())
        finally:
            smmesh.install(None)
        assert await seguito.segui(mesh) is True
    assert nodes.calls == [A, A, B]
    assert json.loads(redis.data[smmesh.ELENCO_KEY])["urls"] == [B]


async def test_the_stream_is_reopened_on_the_pc_node_when_it_is_back():
    """After a restart of the PC the list kept has Luca's node first (it was the one answering): the stream is
    reopened on the starting address (the PC's node) first, so SMTrading stays on the PC's node."""
    luca = "http://192.168.60.146:8471"
    redis = FakeRedis()
    nodes = Nodes(a=directory(Stream([elenco(PC, LUCA)])), **{"192.168.60.146": directory(Stream([]))})
    seguito = smmesh.ElencoNodi(None, redis, None)
    mesh = smmesh.Mesh(url=A, key=KEY, node="DESKTOP-175KBOO").con_elenco([luca, A])
    async with http(nodes) as h:
        seguito.http = h
        assert await seguito.segui(mesh) is True
    assert nodes.calls == [A]
    assert json.loads(redis.data[smmesh.ELENCO_KEY])["urls"][0] == A


async def test_a_node_without_the_directory_is_an_answer_not_a_reason_to_change():
    nodes = Nodes(a=lambda r: httpx.Response(404, json={"error": {"code": "not_found"}}), b=directory(Stream([])))
    seguito = smmesh.ElencoNodi(None, FakeRedis(), None)
    async with http(nodes) as h:
        seguito.http = h
        assert await seguito.segui(MESH) is False
    assert nodes.calls == [A]


async def test_no_node_answers_the_directory():
    seguito = smmesh.ElencoNodi(None, FakeRedis(), None)
    nodes = Nodes()
    async with http(nodes) as h:
        seguito.http = h
        assert await seguito.segui(MESH) is False
    assert nodes.calls == [A, B]


async def test_a_silent_stream_is_a_stream_cut():
    """No data nor «ancora qui» within ELENCO_SILENZIO_S (3 keep-alives missed): the node is gone."""
    seguito = smmesh.ElencoNodi(None, FakeRedis(), None)
    seen = {}

    def a(r):
        seen["read"] = r.extensions["timeout"]["read"]
        return httpx.Response(200, stream=Stream([elenco(PC)], httpx.ReadTimeout))

    async with http(Nodes(a=a)) as h:
        seguito.http = h
        assert await seguito.segui(MESH) is True
    assert seen["read"] == smmesh.ELENCO_SILENZIO_S == 45.0


async def test_run_waits_between_rounds_never_a_tight_loop(monkeypatch):
    pause: list[float] = []

    async def fake_sleep(s):
        pause.append(s)
        if len(pause) >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(smmesh, "_sleep", fake_sleep)
    rounds = iter([True, False, None])

    class Seguito(smmesh.ElencoNodi):
        async def _mesh(self):
            return MESH if next(rounds) is not None else None

        async def segui(self, mesh):
            return pause.__len__() == 0  # first round: a stream that ran; then nobody answers

    clock = iter([0.0, 600.0])  # the first stream ran 10 minutes; then no time passes

    class Orologio:
        def __getattr__(self, name):
            return getattr(time, name)

        def monotonic(self):
            return next(clock, 1000.0)

    monkeypatch.setattr(smmesh, "time", Orologio())
    with pytest.raises(asyncio.CancelledError):
        await Seguito(None, FakeRedis(), None).run()
    assert pause == [smmesh.ELENCO_RIAPRI_S, smmesh.ELENCO_RIPROVA_S, smmesh.ELENCO_SPENTO_S]
    assert min(pause) >= 2.0


async def test_a_stream_that_ends_at_once_is_not_reopened_every_two_seconds(monkeypatch):
    """A node that gives 200 and closes at once (a node that ignores `watch=1`, a proxy): never a request every 2 s,
    the job waits ELENCO_RIPROVA_S as when no node answers."""
    pause: list[float] = []

    async def fake_sleep(s):
        pause.append(s)
        if len(pause) >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(smmesh, "_sleep", fake_sleep)

    class Seguito(smmesh.ElencoNodi):
        async def _mesh(self):
            return MESH

        async def segui(self, mesh):
            return True  # «ran», for no time at all

    with pytest.raises(asyncio.CancelledError):
        await Seguito(None, FakeRedis(), None).run()
    assert pause == [smmesh.ELENCO_RIPROVA_S] * 3


async def test_load_adds_the_list_kept_in_redis(monkeypatch):
    from smtrading.connectors import service

    class Conn:
        enabled = True

    class Session:
        async def get(self, model, name):
            return Conn()

    async def config(session, name):
        return {"project_key": KEY, "base_url": f"{A},{B}"}

    monkeypatch.setattr(service, "get_connector_config", config)
    redis = FakeRedis()
    redis.data[smmesh.ELENCO_KEY] = json.dumps({"urls": [C, A]}).encode()
    assert (await smmesh.load(Session())).indirizzi == (A, B)  # not installed: the starting addresses
    smmesh.install(redis)
    try:
        assert (await smmesh.load(Session())).indirizzi == (A, B, C)
        redis.data[smmesh.ELENCO_KEY] = b"non json"
        assert (await smmesh.load(Session())).indirizzi == (A, B)  # unreadable: the starting addresses
    finally:
        smmesh.install(None)


# -- the «Prova» button of the connector (Connettori): long enough for a second node ---------------------------------

def test_the_connector_test_waits_long_enough_to_try_a_second_node():
    """Decision 17/12: with 10 s to connect, the first node silent (VPN down) must not end the test before the second
    is tried (connect + connect + the read of /smmesh/v1/nodes). The other connectors keep their 10 s."""
    from smtrading.admin import routes_connectors as rc
    from smtrading.newsllm.client import LocalLlm

    need = 2 * smmesh.CONNECT_TIMEOUT_S + smmesh.STATUS_TIMEOUT_S
    assert rc.health_timeout_s(smmesh.SmmeshConnector) >= need
    assert rc.health_timeout_s(LocalLlm) >= need  # the local model with the bus on: the node's /nodes
    assert rc.health_timeout_s(object) == rc.HEALTH_TIMEOUT_S == 10.0
