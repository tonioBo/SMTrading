"""«Sensori del PC»: the worker job (one GET of LibreHardwareMonitor's data.json, a row per reading, 7 days kept, the
Telegram alerts) and the portal's `GET /api/sensori-pc` (every user, read only)."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import func, select
from test_admin_users import env  # noqa: F401

from smtrading.risk.models import AppSetting
from smtrading.sensoripc import job as sjob
from smtrading.sensoripc.job import SensoriPcJob
from smtrading.sensoripc.models import PcSensorSnapshot
from smtrading.telegram.models import TelegramOutbox

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "sensoripc" / "lhm_data.json")
                     .read_text(encoding="utf-8"))
T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
URL = "http://pc.test:8085"


def with_value(sensor_id: str, value: str) -> dict:
    data = copy.deepcopy(FIXTURE)

    def walk(n):
        if n.get("SensorId") == sensor_id:
            n["Value"] = value
        for c in n.get("Children", []):
            walk(c)

    walk(data)
    return data


class Pc:
    """The PC's web server: answers `body` (a dict, or an exception to raise)."""

    def __init__(self, body):
        self.body, self.calls = body, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if isinstance(self.body, Exception):
            raise self.body
        return httpx.Response(200, json=self.body)


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


def make_job(env, pc, clock):
    http = httpx.AsyncClient(transport=httpx.MockTransport(pc))
    env.clients.append(http)
    return SensoriPcJob(env.sm, http, base_url=URL, clock=clock)


async def rows(env):
    async with env.sm() as s:
        return list(await s.scalars(select(PcSensorSnapshot).order_by(PcSensorSnapshot.letto_at)))


async def outbox(env):
    async with env.sm() as s:
        return list(await s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id)))


async def test_a_good_reading_is_stored_without_alerts(env):
    pc, clock = Pc(FIXTURE), Clock()
    out = await make_job(env, pc, clock).tick()
    assert out["ok"] is True and out["avvisi"] == 0
    assert str(pc.calls[0].url) == URL + "/data.json" and pc.calls[0].method == "GET"
    row, = await rows(env)
    assert row.ok and row.errore is None and row.letto_at == T0
    names = {(s["hardware_id"], s["nome"]) for s in row.sensori}
    assert ("/motherboard", "Fan #1") in names and ("/motherboard", "Fan #5") not in names  # hidden: not stored
    assert row.valori["/intelcpu/0/temperature/8"] == 61.0 and row.valori["/lpc/nct6798d/0/fan/0"] == 1224
    assert "/intelcpu/0/load/2" not in row.valori  # not a key sensor
    assert await outbox(env) == []


async def test_unreachable_is_recorded_alerted_after_three_readings_and_recovered(env):
    pc, clock = Pc(httpx.ConnectError("refused")), Clock()
    job = make_job(env, pc, clock)
    for _ in range(3):
        out = await job.tick()
        clock.t += timedelta(minutes=5)
    assert out["ok"] is False and out["errore"] == "connessione non riuscita (ConnectError)"
    got = await rows(env)
    assert len(got) == 3 and not any(r.ok for r in got) and got[0].sensori is None
    msg, = await outbox(env)
    assert msg.source == "system:sorv" and msg.category == "system" and msg.level == "warning"
    assert msg.text == ("🖥️ Sensori del PC\n⚠️ Non leggo più i sensori del PC da 15 minuti: LibreHardwareMonitor "
                        "non risponde (connessione non riuscita (ConnectError)). Controlla che sia aperto sul PC.")
    await job.tick()
    assert len(await outbox(env)) == 1  # no duplicate
    pc.body = FIXTURE
    clock.t += timedelta(minutes=5)
    await job.tick()
    last = (await outbox(env))[-1]
    assert last.level == "info" and last.text.endswith("✅ Sensori del PC di nuovo leggibili.")
    async with env.sm() as s:
        state = await s.scalar(select(AppSetting.value).where(AppSetting.key == sjob.STATE_KEY))
    assert state["irraggiungibile"] == 0 and state["aperti"] == {}


async def test_timeout_and_bad_answers_never_raise(env):
    clock = Clock()
    for body, why in [(httpx.ReadTimeout("slow"), "tempo scaduto dopo 5 s"), ({"x": 1}, "risposta senza sensori")]:
        out = await make_job(env, Pc(body), clock).tick()
        assert out == {"ok": False, "errore": why, "eliminate": 0, "avvisi": 0}
        clock.t += timedelta(minutes=5)

    def not_json(request):
        return httpx.Response(200, text="<html>")

    out = await make_job(env, not_json, clock).tick()
    assert out["errore"] == "risposta non valida (non è JSON)"

    def server_error(request):
        return httpx.Response(500)

    clock.t += timedelta(minutes=5)
    assert (await make_job(env, server_error, clock).tick())["errore"] == "risposta HTTP 500"


async def test_hot_cpu_alerts_once(env):
    pc, clock = Pc(with_value("/intelcpu/0/temperature/8", "91.0 °C")), Clock()
    job = make_job(env, pc, clock)
    await job.tick()
    clock.t += timedelta(minutes=5)
    await job.tick()
    msg, = await outbox(env)
    assert msg.level == "critical"
    assert msg.text == "🖥️ Sensori del PC\n🔥 Processore a 91 °C (soglia 90). Controlla il raffreddamento."


async def test_readings_older_than_seven_days_are_pruned(env):
    async with env.sm() as s, s.begin():
        s.add(PcSensorSnapshot(letto_at=T0 - timedelta(days=7, minutes=1), ok=False, errore="vecchia"))
        s.add(PcSensorSnapshot(letto_at=T0 - timedelta(days=6), ok=False, errore="tenuta"))
    out = await make_job(env, Pc(FIXTURE), Clock()).tick()
    assert out["eliminate"] == 1
    assert [r.errore for r in await rows(env)] == ["tenuta", None]


async def test_api_shape_for_a_viewer(env):
    pc, clock = Pc(FIXTURE), Clock()
    clock.t = datetime.now(UTC) - timedelta(minutes=10)
    job = make_job(env, pc, clock)
    await job.tick()
    clock.t += timedelta(minutes=5)
    await job.tick()
    email, _ = await env.add_user("viewer")
    v = await env.client(email)
    b = (await v.get("/api/sensori-pc")).json()
    assert b["raggiungibile"] is True and b["errore"] is None and b["ogni_minuti"] == 5
    assert b["verdetto"] == "ok" and b["letto_at"] == b["aggiornato_at"]
    assert [g["chiave"] for g in b["gruppi"]] == ["cpu", "gpu", "scheda_madre", "dischi", "ventole"]
    cpu = b["gruppi"][0]
    assert cpu["titolo"] == "Processore" and cpu["hardware"] == ["Intel Core i5-10400"] and cpu["stato"] == "ok"
    assert "80 °C" in cpu["spiegazione"]
    pkg = next(s for s in cpu["principali"] if s["ruolo"] == "cpu_package")
    assert pkg["valore"] == 61.0 and pkg["stato"] == "ok" and pkg["soglia"] == {"attenzione": 80, "caldo": 90}
    assert pkg["storia"] is True and len(b["storia"][pkg["id"]]) == 2
    assert any(s["ruolo"] == "ram_carico" for s in cpu["principali"])
    fans = b["gruppi"][4]
    assert [s["etichetta"] for s in fans["principali"]] == ["Ventola 1", "Ventola 2", "Ventola 3", "Ventola 4"]
    assert all(s["etichetta"].endswith("(%)") for s in fans["altri"]) and len(fans["altri"]) == 4

    pc.body = httpx.ConnectError("x")
    clock.t += timedelta(minutes=1)
    await job.tick()
    b = (await v.get("/api/sensori-pc")).json()
    assert b["raggiungibile"] is False and b["errore"] == "connessione non riuscita (ConnectError)"
    assert b["letto_at"] < b["aggiornato_at"] and len(b["gruppi"]) == 5  # the last good reading still shown

    anon = httpx.AsyncClient(transport=env.transport, base_url="http://test")
    env.clients.append(anon)
    assert (await anon.get("/api/sensori-pc")).status_code == 401


async def test_api_before_any_reading(env):
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    b = (await c.get("/api/sensori-pc")).json()
    assert b == {"aggiornato_at": None, "letto_at": None, "raggiungibile": False, "errore": None, "ogni_minuti": 5,
                 "verdetto": "sconosciuto", "gruppi": [], "storia": {}}
    async with env.sm() as s:
        assert await s.scalar(select(func.count()).select_from(PcSensorSnapshot)) == 0
