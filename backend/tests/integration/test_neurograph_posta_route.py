"""`/api/neurograph-posta`: the «Posta di Sestante», read only for every user, against a fake Sestante; Sestante down
answers 200 with the notice and the last copy, never an error; nothing can be sent."""

# ruff: noqa: F811  (the `admin` fixture of test_admin_markets_explore, imported then requested)

import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_admin_markets_explore import PASSWORD, admin  # noqa: F401

from smtrading.common.config import get_settings
from smtrading.flow import pulses
from smtrading.neurograph import posta

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "neurograph"


@pytest.fixture
def sestante(monkeypatch):
    seen: list[str] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append(self.path)
            name = self.path.rsplit("/", 1)[-1]
            b = (FIX / name).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("SMT_NEUROGRAPH_EXPORT_URL", f"http://127.0.0.1:{srv.server_address[1]}/api/dati/smtrading")
    get_settings.cache_clear()
    yield seen
    srv.shutdown()
    get_settings.cache_clear()


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_posta_and_guida(admin, sestante):
    r = await admin.client.get("/api/neurograph-posta")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["raggiungibile"] is True and b["avviso"] is None and b["aperti"] == 2
    assert [m["numero"] for m in b["messaggi"]] == [7, 2, 1]
    assert b["messaggi"][2] == {"numero": 1, "oggetto": "Benvenuto, e lo stop del 24/11", "mittente": "Neurograph",
                                "quando": "2026-11-30T13:07:49", "aperta": False,
                                "corpo": b["messaggi"][2]["corpo"]}
    g = (await admin.client.get("/api/neurograph-posta/guida")).json()
    assert g["raggiungibile"] is True and "get_forecast" in g["testo"]
    assert sestante == ["/api/smtrading/posta.md", "/api/smtrading/guida.md"]
    await admin.client.get("/api/neurograph-posta")  # the fresh copy: no new call
    assert len(sestante) == 2
    await admin.client.get("/api/neurograph-posta", params={"aggiorna": "true"})
    assert len(sestante) == 3
    assert ("posta", "ok", 2) in await pulses.counted(admin.redis, pulses.NG_POSTA)


async def test_down_keeps_the_last_copy(admin, sestante, monkeypatch):
    assert (await admin.client.get("/api/neurograph-posta")).json()["raggiungibile"] is True
    monkeypatch.setenv("SMT_NEUROGRAPH_EXPORT_URL", f"http://127.0.0.1:{_closed_port()}/api/dati/smtrading")
    get_settings.cache_clear()
    r = await admin.client.get("/api/neurograph-posta", params={"aggiorna": "true"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["raggiungibile"] is False and b["avviso"] == posta.UNREACHABLE
    assert b["aggiornata"] is not None and len(b["messaggi"]) == 3  # the last copy, with its time
    g = (await admin.client.get("/api/neurograph-posta/guida")).json()
    assert g == {"raggiungibile": False, "aggiornata": None, "testo": None, "avviso": posta.UNREACHABLE}


async def test_viewer_reads_and_nothing_is_sent(admin, sestante):
    from smtrading.admin.auth import hash_password
    from smtrading.admin.models import AdminUser

    async with admin.sm() as s:
        s.add(AdminUser(email="viewer-posta@example.com", password_hash=await hash_password(PASSWORD), role="viewer"))
        await s.commit()
    admin.client.cookies.clear()
    r = await admin.client.post("/api/auth/login", json={"email": "viewer-posta@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    admin.client.headers["X-CSRF-Token"] = admin.client.cookies["smt_csrf"]
    assert (await admin.client.get("/api/neurograph-posta")).status_code == 200
    assert (await admin.client.get("/api/neurograph-posta/guida")).status_code == 200
    r = await admin.client.post("/api/neurograph-posta", json={"oggetto": "x", "testo": "y"})
    assert r.status_code in (403, 405)


async def test_needs_a_login(admin, sestante):
    admin.client.cookies.clear()
    assert (await admin.client.get("/api/neurograph-posta")).status_code == 401
