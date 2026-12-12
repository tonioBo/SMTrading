"""The «Fiume dei flussi» knows the jobs of 11–12/12 (owner 12/12): «Ricerca notturna», the «Regista della scheda»
in front of the local model with every job that takes a turn on the GPU, the European sources' news and the
Laboratorio's own messages."""

import itertools
from datetime import UTC, datetime

from smtrading.flow import pulses
from smtrading.flow.events import _pulse_event, gpu_turn_route, ricerca_night_route
from smtrading.flow.map import STATIC_LINKS, STATIC_NODES, link_key
from smtrading.flow.pulses import Pulse

END = datetime(2026, 12, 12, 21, 1, tzinfo=UTC)


def test_ricerca_node_beside_the_twins():
    node = STATIC_NODES["ricerca"]
    assert node["label"] == "Ricerca notturna" and node["kind"] == "core" and node["column"] == 2
    assert node["column"] == STATIC_NODES["twins"]["column"]
    order = list(STATIC_NODES)
    assert order.index("ricerca") == order.index("twins") + 1  # drawn next to «Gemelli senza agenti»
    for words in ("commissioni", "portafogli di prova", "Telegram"):
        assert words in node["description"], words


def test_ricerca_links():
    """Storico prezzi (daily bars) and Database (fee schedule, baskets; the night's results written back) → Ricerca;
    Prezzi → Ricerca (the closed bars of the test portfolios, as the twins); Ricerca → Motore ordini (→ Simulato);
    Ricerca → Telegram (the morning report)."""
    for pair in (("sp", "ricerca"), ("db", "ricerca"), ("px", "ricerca"), ("ricerca", "eng"), ("eng", "sim"),
                 ("ricerca", "tg")):
        assert pair in STATIC_LINKS, pair
    assert link_key("ricerca", "db") == "db|ricerca"  # the results travel back
    assert link_key("eng", "ricerca") == "ricerca|eng"


def test_ricerca_morning_report_comes_from_its_node():
    from smtrading.ricerca.lavoro import SOURCE
    from smtrading.telegram.outbox import ORIGINS, system_origin

    assert "ricerca" in ORIGINS and system_origin(SOURCE) == "ricerca"


def test_ricerca_night_route():
    assert ricerca_night_route("completata", 1200, 3) == (
        ["sp", "ricerca", "db"], ["candele e commissioni", "notte: 1200 prove, 3 candidate"], "ok")
    assert ricerca_night_route("interrotta", 10, 0)[2] == "error"
    assert ricerca_night_route("interrotta", 10, 0)[1][1] == "notte interrotta: 10 prove, 0 candidate"


def test_ricerca_pulses():
    bars = _pulse_event(Pulse(100, END, pulses.TWIN_BARS, ("ricerca",), "ok", 7))
    assert bars["path"] == ["px", "ricerca"] and bars["count"] == 7
    assert _pulse_event(Pulse(100, END, pulses.TWIN_BARS, (), "ok", 7))["path"] == ["px", "twins"]
    orders = _pulse_event(Pulse(100, END, pulses.RICERCA_ORD, (), "ok", 4))
    assert orders["path"] == ["ricerca", "eng"] and orders["hops"] == ["ordini di prova: 4"]
    assert orders["who"] == "ricerca"


def test_regista_node_in_front_of_the_gpu():
    from smtrading.newsllm.regista import ALTRO, LAVORI

    node = STATIC_NODES["regista"]
    assert node["label"] == "Regista della scheda" and node["kind"] == "core" and node["column"] == 2
    assert ("regista", "gpu") in STATIC_LINKS
    for key, spec in LAVORI.items():  # every job that takes a turn is named on the node
        assert key == ALTRO or spec.etichetta in node["description"], spec.etichetta
    assert "banco di prova" in node["description"]


def test_every_gpu_job_has_a_route():
    """Each job of the regista (and the bench) travels from its input to the queue, the card and its output."""
    from smtrading.newsllm.regista import ALTRO, BANCO, LAVORI

    for lavoro in (*LAVORI, BANCO):
        path, hops = gpu_turn_route(lavoro, ok=True)
        i = path.index("regista")
        assert path[i + 1] == "gpu" and len(hops) == len(path) - 1, lavoro
        for a, b in itertools.pairwise(path):
            assert (a, b) in STATIC_LINKS or (b, a) in STATIC_LINKS, (lavoro, a, b)
    assert gpu_turn_route("documenti", ok=True)[0] == ["ds", "regista", "gpu", "db"]
    assert gpu_turn_route("prima_dei_conti", ok=True)[0] == ["px", "regista", "gpu", "db"]
    assert gpu_turn_route("umore", ok=True)[0] == ["ds", "regista", "gpu", "db"]
    assert gpu_turn_route("conference_call", ok=True)[0] == ["ds", "regista", "gpu", "db"]
    assert gpu_turn_route("riassunti", ok=True)[0] == ["sp", "regista", "gpu", "db"]
    assert gpu_turn_route("fonti_eu", ok=True)[0] == ["sp", "regista", "gpu", "sp"]
    assert gpu_turn_route("classificazione", ok=True)[0] == ["sp", "regista", "gpu"]  # the write: news_llm
    assert gpu_turn_route("podcast", ok=True)[0] == ["db", "regista", "gpu"]  # the audio: the outbox (gpu → tg)
    assert gpu_turn_route(BANCO, ok=True)[0] == ["regista", "gpu"]
    assert gpu_turn_route("nessuno", ok=True) == gpu_turn_route(ALTRO, ok=True)
    # a request that gave up stops at the queue
    path, hops = gpu_turn_route("documenti", ok=False)
    assert path == ["ds", "regista"] and hops == ["rinuncia: documenti societari"]


def test_gpu_turn_pulse_event():
    e = _pulse_event(Pulse(100, END, pulses.GPU_TURNO, ("documenti",), "ok", 3))
    assert e["path"] == ["ds", "regista", "gpu", "db"] and e["count"] == 3 and e["who"] == "regista"
    assert e["hops"][1] == "turno: documenti societari"
    e = _pulse_event(Pulse(100, END, pulses.GPU_TURNO, ("classificazione",), "error", 1))
    assert e["path"] == ["sp", "regista"] and e["outcome"] == "error"


def test_gpu_outputs_and_origin():
    """The cards the local model writes (documents, earnings, calls, social mood, digests) go to the Database; its
    messages (sentinel, podcast, prima dei conti, umore) to Telegram from its node."""
    from smtrading.telegram.outbox import system_origin

    assert ("gpu", "db") in STATIC_LINKS and ("gpu", "tg") in STATIC_LINKS
    for path in ("primadeiconti.job", "umore.job", "podcast.servizio", "newsllm.alerts"):
        mod = __import__(f"smtrading.{path}", fromlist=["x"])
        source = getattr(mod, "SOURCE", None) or mod.TG_SOURCE
        assert system_origin(source) == "gpu", path
    desc = STATIC_NODES["gpu"]["description"]
    for words in ("Regista della scheda", "documenti", "podcast", "prima dei conti", "conference call"):
        assert words in desc, words


def test_laboratorio_messages_come_from_the_cage():
    from smtrading.lab.nightly import SOURCE
    from smtrading.telegram.outbox import system_origin

    assert system_origin(SOURCE) == "gabbia" and ("gabbia", "tg") in STATIC_LINKS


def test_broker_side_tells_etoro_marks_and_cash_watch():
    desc = STATIC_NODES["sync"]["description"]
    assert "prezzo eToro" in desc and "movimenti di soldi" in desc


# --- what the jobs count for the river --------------------------------------------------------------------------------
class _Counted:
    def __init__(self):
        self.calls = []

    async def __call__(self, redis, kind, *values, ok=True, n=1, now=None):
        self.calls.append((kind, values, ok, n))


async def test_regista_counts_each_turn_and_each_give_up(monkeypatch):
    import pytest

    from smtrading.newsllm import regista

    counted = _Counted()
    monkeypatch.setattr(regista.pulses, "add", counted)

    async def granted(redis, lavoro, modello, scadenza):
        return None  # fail open: the request goes straight

    monkeypatch.setattr(regista, "_attendi", granted)
    async with regista.turno(object(), "documenti", "m"):
        pass
    async with regista.turno(object(), "sconosciuto", "m"):
        pass

    async def gives_up(redis, lavoro, modello, scadenza):
        raise regista.Rinuncia("troppa attesa")

    monkeypatch.setattr(regista, "_attendi", gives_up)
    with pytest.raises(regista.Rinuncia):
        async with regista.turno(object(), "umore", "m"):
            pass
    async with regista.turno(None, "documenti", "m"):  # no Redis (unit tests, the CLI without one): nothing counted
        pass
    assert counted.calls == [(pulses.GPU_TURNO, ("documenti",), True, 1),
                             (pulses.GPU_TURNO, (regista.ALTRO,), True, 1),
                             (pulses.GPU_TURNO, ("umore",), False, 1)]


def test_ricerca_counts_the_test_orders():
    from smtrading.ricerca.lavoro import ordini

    assert ordini([{"entries": ["a", "b"], "exits": ["c"]}, {"entries": [], "exits": []}, {}]) == 3


async def test_twins_bars_pulse_says_who_read_them(monkeypatch):
    from smtrading.twins import job as twins_job

    counted = _Counted()
    monkeypatch.setattr(twins_job.pulses, "add", counted)

    async def bars(router, sym, tf, n, now):
        return [object()]

    monkeypatch.setattr(twins_job, "fetch_bars", bars)
    for job, values in ((twins_job.TwinsJob(None, None), ()),
                        (twins_job.TwinsJob(None, None, bars_values=("ricerca",)), ("ricerca",))):
        await job._bars([], ["AAA"], END)
        assert counted.calls[-1][:2] == (pulses.TWIN_BARS, values)


async def test_european_sources_news_counted_into_the_history(monkeypatch):
    from contextlib import asynccontextmanager

    from smtrading.fontieu import raccolta
    from smtrading.fontieu.fonti import Fonte

    counted = _Counted()
    monkeypatch.setattr(raccolta.pulses, "add", counted)

    class _S:
        async def commit(self):
            pass

    @asynccontextmanager
    async def sm():
        yield _S()

    async def interesse(s, now):
        return {}

    async def allowed(http, url, cache):
        return None

    async def scarica(http, url):
        return b""

    async def written(s, rows):
        return 4

    async def kept(s, redis, rows):
        pass

    monkeypatch.setattr(raccolta.simboli, "interesse", interesse)
    monkeypatch.setattr(raccolta, "_robots_no", allowed)
    monkeypatch.setattr(raccolta.feed, "scarica", scarica)
    monkeypatch.setattr(raccolta.feed, "parse_feed", lambda body: [])
    monkeypatch.setattr(raccolta, "_rows", lambda f, voci, interesse, now: [])
    monkeypatch.setattr(raccolta, "write_news", written)
    monkeypatch.setattr(raccolta, "_keep_summaries", kept)
    fonte = Fonte(codice="x", nome="X", url="https://x.example/feed", lingua="it", paese="IT", termini="",
                  esito_termini="")
    out = await raccolta.raccogli(sm, "redis", None, [fonte], END)
    assert out["x"]["nuove"] == 4
    assert counted.calls == [(pulses.STORICO_D, ("ds", "notizie"), True, 4)]


def test_health_of_the_new_nodes():
    from smtrading.flow.health import new_jobs_health, regista_node

    assert regista_node({"attivo": False})["state"] == "sconosciuto"
    idle = regista_node({"attivo": True, "banco": None, "modello": "", "in_corso": [], "in_coda": []})
    assert idle == {"state": "ok", "reason": "regista: scheda libera"}
    busy = regista_node({"attivo": True, "banco": None, "modello": "qwen", "in_corso": [{}],
                         "in_coda": [{}, {}]})
    assert busy == {"state": "ok", "reason": "regista: modello qwen, 1 in corso, 2 in coda"}
    assert regista_node({"attivo": True, "banco": {"chi": "x"}, "in_corso": [], "in_coda": [{}]})["reason"] == \
        "regista: banco di prova in corso, 1 in coda"
    sections = {"services": {"status": "ok", "heartbeat_age_s": 1, "jobs": [
        {"name": "ricerca notturna", "status": "ok", "note": None},
        {"name": "notizie modello locale", "status": "problema", "note": "PC spento"}]}}
    nodes = new_jobs_health(sections)
    assert nodes["ricerca"] == {"state": "ok", "reason": "ricerca notturna regolare"}
    assert nodes["gpu"] == {"state": "errore", "reason": "modello locale: PC spento"}
