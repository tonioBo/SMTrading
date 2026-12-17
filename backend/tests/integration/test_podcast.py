"""The daily podcast: the scheduler's windows and dedupe, an episode end to end with the voice service mocked (respx:
no real TTS, no real Telegram), the fallbacks, and the admin API (viewer reads, admin generates)."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_admin_users import env  # noqa: F401

from smtrading import smmesh
from smtrading.common.db import make_engine
from smtrading.jobs.runs import job_done
from smtrading.newsllm import settings as gpu_settings
from smtrading.podcast import job as podcast_job
from smtrading.podcast import servizio
from smtrading.podcast.edizioni import ITA, USA
from smtrading.podcast.models import PodcastEpisode
from smtrading.seed import run_seed
from smtrading.telegram import config as tg_config
from smtrading.telegram.config import TelegramConfig, save_config
from smtrading.telegram.models import TelegramOutbox
from smtrading.useractivity.catalog import ROUTE_ACTIONS

VOCE = "http://voce.test:8095"
MP3 = b"ID3" + b"\x00" * 2000
WED_2235 = datetime(2026, 12, 9, 21, 35, tzinfo=UTC)  # Wednesday 22:35 Rome
WED_2300 = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)  # 23:00 Rome: past the US limit
WED_1805 = datetime(2026, 12, 9, 17, 5, tzinfo=UTC)
SAT_2235 = datetime(2026, 12, 12, 21, 35, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clear_warned():
    tg_config._warned.clear()
    yield
    tg_config._warned.clear()


@pytest.fixture
async def maker(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("SMT_VOCE_URL", VOCE)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await save_config(s, TelegramConfig(bot_token="123456789:AAHsecretSECRETsecret_SECRET-1234567",
                                            chat_id="-100123", enabled=True))
        await s.commit()
    yield sm
    await engine.dispose()


def _voce_ok():
    return respx.post(f"{VOCE}/episodio").mock(return_value=httpx.Response(
        200, content=MP3, headers={"content-type": "audio/mpeg", "x-durata-secondi": "241.5",
                                   "x-segmenti-secondi": '{"apertura": 30.2}'}))


async def _rows(maker, model):
    async with maker() as s:
        return list(await s.scalars(select(model).order_by(model.id)))


# -- windows -------------------------------------------------------------------------


def test_due_windows():
    rome = podcast_job.ROME
    assert podcast_job.due(USA, datetime(2026, 12, 9, 22, 29, tzinfo=rome)) == "prima"
    assert podcast_job.due(USA, datetime(2026, 12, 9, 22, 30, tzinfo=rome)) == "ora"
    assert podcast_job.due(USA, datetime(2026, 12, 9, 22, 55, tzinfo=rome)) == "tardi"
    assert podcast_job.due(ITA, datetime(2026, 12, 9, 18, 0, tzinfo=rome)) == "ora"
    assert podcast_job.due(ITA, datetime(2026, 12, 9, 20, 0, tzinfo=rome)) == "tardi"


# -- an episode end to end -------------------------------------------------------------


@respx.mock
async def test_episode_generated_and_queued_as_audio(maker):
    route = _voce_ok()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=True, origine="richiesta")
    assert esito.stato == "inviato" and esito.durata_s == 241.5
    sent = route.calls[0].request
    body = json.loads(sent.content)
    assert set(body) == {"edizione", "seed", "segmenti"}  # the voice B off (default): the request of before
    assert body["edizione"] == "usa" and [s["tipo"] for s in body["segmenti"]] == [
        "apertura", "conti", "segnali", "notizie", "chiusura"]
    assert body["segmenti"][0]["testo"].startswith("Benvenuti a SMTrading Wall Street")
    ep = (await _rows(maker, PodcastEpisode))[-1]
    assert (ep.edizione, ep.stato, ep.titolo, ep.audio_bytes) == ("usa", "inviato", "SMTrading · Wall Street · 09/12",
                                                                   len(MP3))
    assert "segnali" in " ".join(ep.narrazione["mancanti"])  # no signals cache in Redis: told, not invented
    out = (await _rows(maker, TelegramOutbox))[-1]
    assert out.id == ep.outbox_id and out.source == "system:gpu" and out.category == "daily"
    assert out.document_meta == {"kind": "audio", "title": "SMTrading · Wall Street · 09/12",
                                 "performer": "SMTrading", "duration": 242}
    assert out.document_name == "smtrading-wall-street-2026-12-09.mp3" and out.text.startswith("🇺🇸")


@respx.mock
async def test_voice_down_text_fallback_or_nothing(maker):
    respx.post(f"{VOCE}/episodio").mock(side_effect=httpx.ConnectError("down"))
    async with httpx.AsyncClient() as http:
        quiet = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=True, origine="programma",
                                      testo_se_muto=False)
        assert quiet.stato == "errore" and "non raggiungibile" in quiet.errore
        assert await _rows(maker, TelegramOutbox) == []
        loud = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=True, origine="programma")
    out = await _rows(maker, TelegramOutbox)
    assert len(out) == 1 and out[0].text.startswith(servizio.NO_AUDIO) and out[0].document_name is None
    eps = await _rows(maker, PodcastEpisode)
    assert [e.stato for e in eps] == ["errore", "errore"] and eps[-1].outbox_id == out[0].id
    assert loud.episodio_id == eps[-1].id and eps[0].outbox_id is None


@respx.mock
async def test_not_sent_when_not_asked(maker):
    _voce_ok()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, ITA, WED_1805, invia=False, origine="richiesta")
    assert esito.stato == "pronto" and await _rows(maker, TelegramOutbox) == []
    assert esito.copione.titolo == "SMTrading · Europa · 09/12"


# -- the voice B (E16, VoxCPM2 through the bus SMMesh only: no Kokoro when it fails, Matteo 17/12) ---------------

BUS = "http://host.docker.internal:8471"  # the smmesh connector's default address
BUS_KEY = "smk-podcast-voce-b-1234"
WAV_B = b"RIFF" + b"\x00" * 4000
MP3_B = b"ID3" + b"\x01" * 3000


async def _voce_b(maker, on: bool, *, bus: bool = True):
    from smtrading.connectors.service import update_connector

    async with maker() as s:
        await gpu_settings.save_switches(s, {"podcast_voce_b": on})
        if bus:
            await update_connector(s, "smmesh", enabled=True, config={"project_key": BUS_KEY})
        await s.commit()


def _bus(speech: httpx.Response | Exception, eta_s: int | None = 240):
    """The fake bus: the estimate, the speech; the routes for the counts."""
    eta = respx.get(f"{BUS}/smmesh/v1/eta").mock(
        return_value=httpx.Response(200, json={"model": "voxcpm2", "eta_s": eta_s, "node": "DESKTOP-175KBOO"})
        if eta_s is not None else httpx.Response(503, json={"error": {"code": "no_node_available"}}))
    sp = respx.post(f"{BUS}/v1/audio/speech")
    if isinstance(speech, Exception):
        sp.mock(side_effect=speech)
    else:
        sp.mock(return_value=speech)
    return eta, sp


def _codifica():
    return respx.post(f"{VOCE}/codifica").mock(return_value=httpx.Response(
        200, content=MP3_B, headers={"content-type": "audio/mpeg", "x-durata-secondi": "245"}))


def _kokoro_never():
    return respx.post(f"{VOCE}/episodio").mock(side_effect=AssertionError("Kokoro with the voice B on"))


async def _system_alerts(maker):
    return [r for r in await _rows(maker, TelegramOutbox) if r.category == "system"]


async def _bus_health(maker):
    from smtrading.connectors.models import Connector

    async with maker() as s:
        c = await s.get(Connector, "smmesh")
        return c.health_status, c.last_error


@respx.mock
async def test_voce_b_through_the_bus(maker, monkeypatch):
    await _voce_b(maker, True)
    monkeypatch.setattr(servizio, "_orologio", lambda: WED_2235.timestamp())
    eta, sp = _bus(httpx.Response(200, content=WAV_B, headers={
        "content-type": "audio/wav", "x-segmenti-secondi": '{"apertura": 31.0}', "X-Smmesh-Eta": "290",
        "X-Smmesh-Node": "DESKTOP-175KBOO"}))
    cod = _codifica()
    kokoro = _kokoro_never()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=True, origine="programma")
    assert esito.stato == "inviato" and esito.durata_s == 245
    assert eta.call_count == 1 and sp.call_count == 1 and cod.call_count == 1 and kokoro.call_count == 0
    req = sp.calls[0].request
    assert req.headers["authorization"] == f"Bearer {BUS_KEY}" and req.headers["x-smmesh-priority"] == "fondo"
    body = json.loads(req.content)
    assert body["model"] == "voxcpm2" and body["voice"] == "b" and body["response_format"] == "wav"
    assert [x["tipo"] for x in body["segmenti"]] == ["apertura", "conti", "segnali", "notizie", "chiusura"]
    assert cod.calls[0].request.content == WAV_B
    ep = (await _rows(maker, PodcastEpisode))[-1]
    assert ep.narrazione["voce"] == "voxcpm2" and "voce_nota" not in ep.narrazione
    assert ep.narrazione["voce_eta_s"] == 240 and ep.narrazione["voce_eta_risposta_s"] == 290
    assert ep.narrazione["voce_nodo"] == "DESKTOP-175KBOO"
    assert ep.segmenti_s == {"apertura": 31.0} and ep.audio_bytes == len(MP3_B)
    async with maker() as s:  # `audio` is deferred: read it in a session
        assert await s.scalar(select(PodcastEpisode.audio).where(PodcastEpisode.id == ep.id)) == MP3_B
    assert await _system_alerts(maker) == []
    assert (await _bus_health(maker))[0] == "ok"


@respx.mock
async def test_voce_b_bus_fails_no_kokoro_last_call_text_and_alert(maker, monkeypatch):
    await _voce_b(maker, True)
    monkeypatch.setattr(servizio, "_orologio", lambda: WED_2235.timestamp())
    _bus(httpx.Response(503, json={"error": {"code": "vram_insufficient", "message": "scheda con 3.0 GB liberi"}}),
         eta_s=600)
    kokoro = _kokoro_never()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=True, origine="programma")
    assert kokoro.call_count == 0 and esito.stato == "errore" and "vram_insufficient" in esito.errore
    ep = (await _rows(maker, PodcastEpisode))[-1]
    assert ep.stato == "errore" and ep.audio_bytes is None
    assert ep.narrazione["voce"] == "voxcpm2" and "503" in ep.narrazione["voce_nota"]
    assert ep.narrazione["voce_eta_s"] == 600
    out = [r for r in await _rows(maker, TelegramOutbox) if r.category != "system"]
    assert len(out) == 1 and out[0].text.startswith(servizio.NO_AUDIO_B)  # the written summary as before
    (alert,) = await _system_alerts(maker)
    assert alert.level == "warning" and "Wall Street" in alert.text and "vram_insufficient" in alert.text
    assert "pronta tra ~10 min" in alert.text and "Nessun ripiego" in alert.text
    status, err = await _bus_health(maker)
    assert status == "error" and err.startswith("SMMesh: voce B del podcast non riuscita")


@respx.mock
async def test_voce_b_node_off_first_attempt_nothing_sent_no_alert(maker, monkeypatch):
    """Not the last attempt (`testo_se_muto` False, as the job's first try): nothing queued, no alert, the job
    retries; the bus «attenzione»."""
    await _voce_b(maker, True)
    monkeypatch.setattr(servizio, "_orologio", lambda: WED_2235.timestamp())
    _eta, sp = _bus(httpx.ConnectError("refused"), eta_s=None)
    kokoro = _kokoro_never()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=True, origine="programma",
                                      testo_se_muto=False)
    assert esito.stato == "errore" and kokoro.call_count == 0 and sp.call_count == 1
    assert await _rows(maker, TelegramOutbox) == []
    ep = (await _rows(maker, PodcastEpisode))[-1]
    assert "nodo spento" in ep.narrazione["voce_nota"] and "voce_eta_s" not in ep.narrazione
    assert await _bus_health(maker) == ("error", smmesh.NODO_NON_RAGGIUNGIBILE)  # main's words for a pause


@respx.mock
async def test_voce_b_too_late_no_call_no_kokoro(maker, monkeypatch):
    await _voce_b(maker, True)
    late = datetime(2026, 12, 9, 21, 44, tzinfo=UTC).timestamp()  # 22:44 Rome: past the queue's 22:43
    monkeypatch.setattr(servizio, "_orologio", lambda: late)
    eta, sp = _bus(httpx.Response(200, content=WAV_B, headers={"content-type": "audio/wav"}))
    kokoro = _kokoro_never()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=False, origine="programma")
    assert esito.stato == "errore" and eta.call_count == 0 and sp.call_count == 0 and kokoro.call_count == 0
    assert "tardi" in (await _rows(maker, PodcastEpisode))[-1].narrazione["voce_nota"]
    assert (await _bus_health(maker))[0] != "error"  # late is not the bus's fault
    assert len(await _system_alerts(maker)) == 1  # testo_se_muto (default True): said


@respx.mock
async def test_voce_b_on_bus_off_no_kokoro(maker, monkeypatch):
    await _voce_b(maker, True, bus=False)
    kokoro = _kokoro_never()
    async with httpx.AsyncClient() as http:
        esito = await servizio.genera(maker, None, None, http, USA, WED_2235, invia=False, origine="richiesta")
    assert esito.stato == "errore" and kokoro.call_count == 0
    assert "spento" in (await _rows(maker, PodcastEpisode))[-1].narrazione["voce_nota"]
    (alert,) = await _system_alerts(maker)
    assert "la puntata audio non c'è" in alert.text


@respx.mock
async def test_voce_b_off_kokoro_as_before(maker, monkeypatch):
    await _voce_b(maker, False)
    eta, sp = _bus(httpx.Response(200, content=WAV_B, headers={"content-type": "audio/wav"}))
    route = _voce_ok()
    async with httpx.AsyncClient() as http:
        await servizio.genera(maker, None, None, http, USA, WED_2235, invia=False, origine="programma")
    assert set(json.loads(route.calls[0].request.content)) == {"edizione", "seed", "segmenti"}
    assert eta.call_count == 0 and sp.call_count == 0
    assert (await _rows(maker, PodcastEpisode))[-1].narrazione["voce"] == "kokoro"


async def test_decision_tickers_and_accounts_spoken_in_full(maker):
    from smtrading.activity.models import Decision
    from smtrading.agents.models import Agent
    from smtrading.instruments.models import AssetClass, Instrument
    from smtrading.podcast.copione import componi
    from smtrading.podcast.fatti import Raccoglitore

    async with maker() as s:
        agent = (await s.scalars(select(Agent).limit(1))).one()
        if await s.scalar(select(Instrument.symbol).where(Instrument.symbol == "PANW")) is None:
            s.add(Instrument(symbol="PANW", name="Palo Alto Networks, Inc.", asset_class=AssetClass.us_equity,
                             market="NASDAQ", currency="USD"))
        s.add(Decision(agent_id=agent.id, kind="other", summary="Ingresso PANW su REA", outcome="approvata",
                       created_at=datetime(2026, 12, 9, 20, 0, tzinfo=UTC)))
        await s.commit()
    fatti = await Raccoglitore(maker, None, None).raccogli(USA, WED_2235)
    c = componi(fatti)
    assert "Ingresso Palo Alto Networks sul conto reale USA, approvata" in c.segmenti[2].testo


# -- the scheduler -------------------------------------------------------------------------


@respx.mock
async def test_job_sends_once_per_day_and_edition(maker):
    _voce_ok()
    async with httpx.AsyncClient() as http:
        job = podcast_job.PodcastJob(maker, None, None, http, clock=lambda: WED_2235)
        assert await job.tick() == ["usa"]
        assert await job.tick() == []
        again = podcast_job.PodcastJob(maker, None, None, http, clock=lambda: WED_2235)  # a restarted worker
        assert await again.tick() == []
    async with maker() as s:
        assert await job_done(s, "podcast.usa", "2026-12-09")
        assert not await job_done(s, "podcast.ita", "2026-12-09")  # past 20:00: skipped, never claimed
    assert len([o for o in await _rows(maker, TelegramOutbox) if o.document_meta]) == 1


@respx.mock
async def test_job_skips_late_weekend_and_switched_off(maker):
    route = _voce_ok()
    async with httpx.AsyncClient() as http:
        assert await podcast_job.PodcastJob(maker, None, None, http, clock=lambda: WED_2300).tick() == []
        assert await podcast_job.PodcastJob(maker, None, None, http, clock=lambda: SAT_2235).tick() == []
        async with maker() as s:
            await gpu_settings.save_switches(s, {"podcast_usa": False})
            await s.commit()
        assert await podcast_job.PodcastJob(maker, None, None, http, clock=lambda: WED_2235).tick() == []
        async with maker() as s:
            await gpu_settings.save_switches(s, {"podcast_usa": True, "podcast": False})
            await s.commit()
        assert await podcast_job.PodcastJob(maker, None, None, http, clock=lambda: WED_2235).tick() == []
    assert route.call_count == 0


@respx.mock
async def test_job_retries_once_then_sends_text(maker):
    respx.post(f"{VOCE}/episodio").mock(side_effect=httpx.ConnectError("down"))
    t = {"now": WED_2235}
    async with httpx.AsyncClient() as http:
        job = podcast_job.PodcastJob(maker, None, None, http, clock=lambda: t["now"])
        assert await job.tick() == ["usa"]
        assert await _rows(maker, TelegramOutbox) == []
        assert await job.tick() == []  # waits RETRY_S
        t["now"] = WED_2235.replace(minute=41)
        assert await job.tick() == ["usa"]
    out = await _rows(maker, TelegramOutbox)
    assert len(out) == 1 and out[0].text.startswith(servizio.NO_AUDIO)


# -- D2: the audio of the episodes older than 30 days is emptied (Matteo 15/12) ----------------------------------


async def _episode(maker, created_at, audio=MP3):
    async with maker() as s:
        e = PodcastEpisode(edizione="usa", giorno=created_at.date(), stato="inviato", titolo=f"T {created_at:%d/%m}",
                           copione=[{"tipo": "apertura", "testo": "Benvenuti"}], sommario="riassunto", narrazione={},
                           audio=audio, audio_bytes=len(audio) if audio else None, origine="programma",
                           created_at=created_at)
        s.add(e)
        await s.commit()
        return e.id


async def _audio(maker, eid):
    async with maker() as s:
        row = (await s.execute(select(PodcastEpisode.audio, PodcastEpisode.audio_bytes, PodcastEpisode.titolo,
                                      PodcastEpisode.copione, PodcastEpisode.sommario)
                               .where(PodcastEpisode.id == eid))).one()
        return tuple(row)


async def test_the_audio_older_than_30_days_is_emptied_once_a_night(maker):
    from datetime import timedelta

    from smtrading.podcast import pulizia
    now = datetime(2026, 12, 16, 2, 30, tzinfo=UTC)  # 03:30 Rome
    old = await _episode(maker, now - timedelta(days=31))
    edge = await _episode(maker, now - timedelta(days=29, hours=23))
    mute = await _episode(maker, now - timedelta(days=40), audio=None)
    async with maker() as s:
        assert await pulizia.svuota_audio(s, now) == 1
        await s.commit()
    assert await _audio(maker, old) == (None, None, "T 15/11", [{"tipo": "apertura", "testo": "Benvenuti"}],
                                        "riassunto")
    assert (await _audio(maker, edge))[:2] == (MP3, len(MP3))
    assert (await _audio(maker, mute))[0] is None
    async with maker() as s:  # idempotent
        assert await pulizia.svuota_audio(s, now) == 0

    # the job: once per Rome day, from PULIZIA_AT on (before it nothing)
    late = now + timedelta(days=2)  # `edge` is now 31 days old
    async with httpx.AsyncClient() as http:
        early = podcast_job.PodcastJob(maker, None, None, http, clock=lambda: late.replace(hour=0))  # 01:00 Rome
        await early.tick()
        assert (await _audio(maker, edge))[0] == MP3
        job = podcast_job.PodcastJob(maker, None, None, http, clock=lambda: late)
        await job.tick()
        assert (await _audio(maker, edge))[:2] == (None, None)
        assert job.pulizia_info()["svuotati"] == 1 and "avviso" not in job.pulizia_info()


# -- admin API -------------------------------------------------------------------------


async def test_api_lists_plays_and_generates(env, monkeypatch):
    admin, _ = await env.add_user("admin")
    viewer, _ = await env.add_user("viewer")
    async with env.sm() as s:
        s.add(PodcastEpisode(edizione="usa", giorno=WED_2235.date(), stato="pronto", titolo="SMTrading · Wall Street",
                             copione=[{"tipo": "apertura", "testo": "Benvenuti"}], sommario="x", narrazione={},
                             audio=MP3, audio_bytes=len(MP3), origine="richiesta"))
        await s.commit()
    v = await env.client(viewer)
    r = await v.get("/api/podcast/episodi")
    assert r.status_code == 200 and r.json()["items"][0]["titolo"] == "SMTrading · Wall Street"
    assert "audio" not in r.json()["items"][0]
    eid = r.json()["items"][0]["id"]
    a = await v.get(f"/api/podcast/episodi/{eid}/audio")
    assert a.status_code == 200 and a.headers["content-type"] == "audio/mpeg" and a.content == MP3
    assert (await v.get("/api/podcast/episodi/999999/audio")).status_code == 404
    st = (await v.get("/api/podcast")).json()
    assert [e["ora"] for e in st["edizioni"]] == ["18:00", "22:30"] and st["voce"]["raggiungibile"] is False
    assert (await v.post("/api/podcast/usa/genera", json={})).status_code == 403

    calls = []

    async def fake_genera(*args, **kw):
        calls.append(kw)

    monkeypatch.setattr("smtrading.admin.routes_podcast.genera", fake_genera)
    c = await env.client(admin)
    assert (await c.post("/api/podcast/xyz/genera", json={})).status_code == 400
    r = await c.post("/api/podcast/usa/genera", json={"invia": False})
    assert r.status_code == 202 and r.json() == {"avviato": "usa"}
    for _ in range(50):
        if calls:
            break
        await asyncio.sleep(0.02)
    assert calls and calls[0]["invia"] is False and calls[0]["origine"] == "richiesta"
    assert ROUTE_ACTIONS[("POST", "/api/podcast/{edizione}/genera")] == "system.podcast_generate"
