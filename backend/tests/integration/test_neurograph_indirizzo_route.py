"""`/api/neurograph-indirizzo`: Sestante's connection details edited from the portal (admin only, audited), the
precedence over the env values, the connection test (never a POST), and the readers following the stored value."""

# ruff: noqa: F811  (the `admin` fixture of test_admin_markets_explore, imported then requested)

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from sqlalchemy import select
from test_admin_markets_explore import PASSWORD, admin  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.common.config import get_settings
from smtrading.neurograph import indirizzo

D = indirizzo.DEFAULTS


@pytest.fixture
def sestante():
    seen: list[tuple[str, str]] = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _answer(self, code: int, body: bytes = b"") -> None:
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            seen.append(("GET", self.path))
            self._answer(200, b"## 1. Prova\nSestante \xc2\xb7 2026-12-04T10:00:00 \xc2\xb7 aperta\n> ciao\n")

        def do_HEAD(self):
            seen.append(("HEAD", self.path))
            self._answer(405)

        def do_POST(self):
            seen.append(("POST", self.path))
            self._answer(500)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], seen
    srv.shutdown()


async def test_env_values_until_saved(admin, monkeypatch):
    monkeypatch.setenv("SMT_NEUROGRAPH_EXPORT_URL", "http://10.0.0.7:18088/api/dati/smtrading")
    get_settings.cache_clear()
    b = (await admin.client.get("/api/neurograph-indirizzo")).json()
    assert b["origine"] == "server" and b["valori"]["host"] == "10.0.0.7" and b["predefiniti"] == D
    assert b["attivi"]["dati"] == "http://10.0.0.7:18088/api/dati/smtrading" and b["attivi"]["serie"] is None
    assert b["url"]["posta"] == "http://10.0.0.7:18088/api/smtrading/posta.md"
    assert b["chiave_impostata"] is False and "SMT_NEUROGRAPH_EXPORT_KEY" in b["nota_chiave"]
    assert "key" not in str(b["valori"]).lower()


async def test_save_validate_audit_and_readers_follow(admin, sestante):
    port, seen = sestante
    bad = await admin.client.put("/api/neurograph-indirizzo", json={**D, "porta": 70000})
    assert bad.status_code in (400, 422) and "Porta" in bad.text
    bad = await admin.client.put("/api/neurograph-indirizzo", json={**D, "host": "u:p@h"})
    assert bad.status_code in (400, 422)
    v = {**D, "host": "127.0.0.1", "porta": port, "timeout_posta_s": 5}
    r = await admin.client.put("/api/neurograph-indirizzo", json=v)
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["origine"] == "portale" and b["valori"] == v
    assert b["attivi"]["serie"] == f"http://127.0.0.1:{port}/api/serie"
    async with admin.sm() as s:
        audit = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == "admin:neurograph_indirizzo"))).all()
    assert len(audit) == 1 and audit[0].params["porta"] == port
    # the mailbox now reads from the stored address, at once
    p = (await admin.client.get("/api/neurograph-posta")).json()
    assert p["raggiungibile"] is True and p["messaggi"][0]["oggetto"] == "Prova"
    assert ("GET", "/api/smtrading/posta.md") in seen
    # every use switched off: the mailbox is not called and says so
    r = await admin.client.put("/api/neurograph-indirizzo", json={**v, "posta_on": False, "strumenti_on": False})
    assert r.json()["attivi"]["posta"] is None and r.json()["attivi"]["serie"] is None
    n = len(seen)
    p = (await admin.client.get("/api/neurograph-posta")).json()
    assert p["raggiungibile"] is False and "spenta" in p["avviso"] and len(seen) == n


async def test_prova_never_posts(admin, sestante):
    port, seen = sestante
    r = await admin.client.post("/api/neurograph-indirizzo/prova", json={**D, "host": "127.0.0.1", "porta": port})
    assert r.status_code == 200, r.text
    res = {x["uso"]: x for x in r.json()["risultati"]}
    assert all(x["ok"] for x in res.values()), res
    assert res["serie"]["esito"] == "risponde (HTTP 405)" and res["guida"]["url"].endswith("/api/smtrading/guida.md")
    assert sorted(seen) == [("GET", "/api/smtrading/guida.md"), ("GET", "/api/smtrading/posta.md"),
                            ("HEAD", "/api/dati/smtrading"), ("HEAD", "/api/serie")]
    down = await admin.client.post("/api/neurograph-indirizzo/prova",
                                   json={**D, "host": "127.0.0.1", "porta": 9, "timeout_posta_s": 2})
    assert not any(x["ok"] for x in down.json()["risultati"])


async def test_viewer_cannot_read_or_edit(admin):
    from smtrading.admin.auth import hash_password
    from smtrading.admin.models import AdminUser

    async with admin.sm() as s:
        s.add(AdminUser(email="viewer-ind@example.com", password_hash=await hash_password(PASSWORD), role="viewer"))
        await s.commit()
    admin.client.cookies.clear()
    r = await admin.client.post("/api/auth/login", json={"email": "viewer-ind@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    admin.client.headers["X-CSRF-Token"] = admin.client.cookies["smt_csrf"]
    assert (await admin.client.get("/api/neurograph-indirizzo")).status_code == 403
    assert (await admin.client.put("/api/neurograph-indirizzo", json=D)).status_code == 403
    assert (await admin.client.post("/api/neurograph-indirizzo/prova", json={})).status_code == 403
