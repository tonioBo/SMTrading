"""«Sensori del PC»: the worker job (one GET of LibreHardwareMonitor's data.json a minute, a row per reading thinned
with age and kept 30 days, the Telegram alerts) and the portal's `GET /api/sensori-pc` (every user, read only)."""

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


async def test_unreachable_is_recorded_alerted_after_fifteen_minutes_and_recovered(env):
    pc, clock = Pc(httpx.ConnectError("refused")), Clock()
    job = make_job(env, pc, clock)
    for _ in range(16):  # minutes 0 … 15
        out = await job.tick()
        clock.t += timedelta(minutes=1)
    assert out["ok"] is False and out["errore"] == "connessione non riuscita (ConnectError)"
    got = await rows(env)
    assert len(got) == 16 and not any(r.ok for r in got) and got[0].sensori is None
    msg, = await outbox(env)
    assert msg.source == "system:sorv" and msg.category == "system" and msg.level == "warning"
    assert msg.text == ("🖥️ Sensori del PC\n⚠️ Non leggo più i sensori del PC da 15 minuti: LibreHardwareMonitor "
                        "non risponde (connessione non riuscita (ConnectError)). Controlla che sia aperto sul PC.")
    await job.tick()
    assert len(await outbox(env)) == 1  # no duplicate
    pc.body = FIXTURE
    clock.t += timedelta(minutes=1)
    await job.tick()
    last = (await outbox(env))[-1]
    assert last.level == "info" and last.text.endswith("✅ Sensori del PC di nuovo leggibili.")
    async with env.sm() as s:
        state = await s.scalar(select(AppSetting.value).where(AppSetting.key == sjob.STATE_KEY))
    assert state["irraggiungibile"] == {} and state["aperti"] == {}


async def test_timeout_and_bad_answers_never_raise(env):
    clock = Clock()
    for body, why in [(httpx.ReadTimeout("slow"), "tempo scaduto dopo 5 s"), ({"x": 1}, "risposta senza sensori")]:
        out = await make_job(env, Pc(body), clock).tick()
        assert out == {"ok": False, "errore": why, "eliminate": 0, "compattate": 0, "avvisi": 0}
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
    clock.t += timedelta(minutes=1)
    await job.tick()
    msg, = await outbox(env)
    assert msg.level == "critical"
    assert msg.text == "🖥️ Sensori del PC\n🔥 Processore a 91 °C (soglia 90). Controlla il raffreddamento."


async def test_history_is_thinned_with_age_and_kept_thirty_days(env):
    """Whole readings for 24 hours; older only their values, one per 5 minutes up to 7 days then one per 15; older
    than 30 days deleted. Of a bucket the earliest good reading is kept."""
    full = [{"id": "/x", "valore": 1}]
    async with env.sm() as s, s.begin():
        def add(at, ok=True, tag=None):
            s.add(PcSensorSnapshot(letto_at=at, ok=ok, errore=None if ok else tag, sensori=full if ok else None,
                                   valori={"/t": 60.0, "tag": tag} if ok else None))
        for m in range(10):  # a reading a minute, 23 h ago: untouched
            add(T0 - timedelta(hours=23, minutes=m), tag=f"recente {m}")
        base = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)  # 30 hours before T0, at a bucket's start
        add(base, ok=False, tag="fallita")  # a failed reading first in its bucket: the good one is kept
        for m in range(1, 10):
            add(base + timedelta(minutes=m), tag=f"30h {m}")
        old = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)  # 10 days before T0
        for m in range(30):
            add(old + timedelta(minutes=m), tag=f"10g {m}")
        add(T0 - timedelta(days=30, minutes=1), tag="troppo vecchia")
    out = await make_job(env, Pc(FIXTURE), Clock()).tick()
    got = await rows(env)
    tags = [(r.valori or {}).get("tag") for r in got]
    assert tags == ["10g 0", "10g 15", "30h 1", "30h 5"] + [f"recente {m}" for m in range(9, -1, -1)] + [None]
    assert out["eliminate"] == 1 + 8 + 28
    assert all(r.sensori is None for r in got[:4]) and all(r.sensori for r in got[4:])
    assert out["compattate"] == 4
    again = await make_job(env, Pc(FIXTURE), Clock()).tick()  # nothing left to do
    assert again["eliminate"] == 0 and again["compattate"] == 0


async def test_api_shape_for_a_viewer(env):
    pc, clock = Pc(FIXTURE), Clock()
    clock.t = datetime.now(UTC) - timedelta(minutes=10)
    job = make_job(env, pc, clock)
    await job.tick()
    clock.t += timedelta(minutes=1)
    await job.tick()
    email, _ = await env.add_user("viewer")
    v = await env.client(email)
    b = (await v.get("/api/sensori-pc")).json()
    assert b["raggiungibile"] is True and b["errore"] is None and b["ogni_minuti"] == 1
    assert b["verdetto"] == "ok" and b["letto_at"] == b["aggiornato_at"] and b["periodo"] == "24h"
    assert [g["chiave"] for g in b["gruppi"]] == ["cpu", "gpu", "scheda_madre", "dischi", "ventole"]
    cpu = b["gruppi"][0]
    assert cpu["titolo"] == "Processore" and cpu["hardware"] == ["Intel Core i5-10400"] and cpu["stato"] == "ok"
    assert "80 °C" in cpu["spiegazione"]
    pkg = next(s for s in cpu["principali"] if s["ruolo"] == "cpu_package")
    assert pkg["valore"] == 61.0 and pkg["stato"] == "ok" and pkg["soglia"] == {"attenzione": 80, "caldo": 90}
    assert pkg["storia"] is True and 1 <= len(b["storia"][pkg["id"]]) <= 2  # averaged per 5 minutes
    assert b["estremi"][pkg["id"]] == [61.0, 61.0]
    week = (await v.get("/api/sensori-pc", params={"periodo": "7g"})).json()
    assert week["periodo"] == "7g" and len(week["storia"][pkg["id"]]) == 1 and week["gruppi"] == b["gruppi"]
    assert (await v.get("/api/sensori-pc", params={"periodo": "1anno"})).status_code == 400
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
    assert b == {"aggiornato_at": None, "letto_at": None, "raggiungibile": False, "errore": None, "ogni_minuti": 1,
                 "verdetto": "sconosciuto", "gruppi": [], "periodo": "24h", "storia": {}, "estremi": {}}
    async with env.sm() as s:
        assert await s.scalar(select(func.count()).select_from(PcSensorSnapshot)) == 0
