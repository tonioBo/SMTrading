"""`/api/lab-istantanea`: the switch of the lab's nightly Sestante snapshot (off by default) and the last nights."""

# ruff: noqa: F811  (the `admin` fixture of test_admin_markets_explore, imported then requested)

from datetime import UTC, date, datetime

from sqlalchemy import select
from test_admin_markets_explore import admin  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.lab import snapshot
from smtrading.lab.snapshot_models import FundamentalsSnapshot, SestanteSnapshot


async def test_off_by_default_switched_on_and_audited(admin):
    r = await admin.client.get("/api/lab-istantanea")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["sestante_on"] is False and b["titoli_sestante"] == snapshot.SESTANTE_N
    assert b["strumenti"] == ["forecast", "regime", "trend"]
    assert b["fondamentali"] == {"giorno": None, "righe": 0} and b["sestante"] == {"giorno": None, "ok": 0, "errori": 0,
                                                                                    "senza_barre": 0}

    r = await admin.client.put("/api/lab-istantanea", json={"sestante_on": True})
    assert r.status_code == 200, r.text
    assert r.json()["sestante_on"] is True
    assert (await admin.client.get("/api/lab-istantanea")).json()["sestante_on"] is True
    async with admin.sm() as s:
        assert await snapshot.load_sestante_on(s) is True
        audit = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == "admin:lab_istantanea"))).all()
    assert audit and audit[-1].params["sestante_on"] is True

    bad = await admin.client.put("/api/lab-istantanea", json={"sestante_on": "si"})
    assert bad.status_code == 400


async def test_shows_the_last_night(admin):
    async with admin.sm() as s, s.begin():
        s.add(FundamentalsSnapshot(day=date(2026, 12, 8), symbol="AAPL", provider="router",
                                   collected_at=datetime(2026, 12, 8, 23, tzinfo=UTC)))
    b = (await admin.client.get("/api/lab-istantanea")).json()
    assert b["fondamentali"] == {"giorno": "2026-12-08", "righe": 1}


async def test_short_history_rows_are_not_counted_as_sestante_errors(admin):
    at = datetime(2026, 12, 8, 23, tzinfo=UTC)
    day = date(2026, 12, 8)
    async with admin.sm() as s, s.begin():
        s.add_all([
            SestanteSnapshot(day=day, symbol="AAPL", tool="forecast", asked_at=at, answered_at=at, status="ok"),
            SestanteSnapshot(day=day, symbol="AAPL", tool="regime", asked_at=at, status="errore",
                             message="Sestante did not answer: HTTPStatusError", http_status=503),
            SestanteSnapshot(day=day, symbol="NEW", tool="trend", asked_at=at, status="errore",
                             message=f"{snapshot.BARS_SHORT} (150 < 220)"),
        ])
    b = (await admin.client.get("/api/lab-istantanea")).json()
    assert b["sestante"] == {"giorno": "2026-12-08", "ok": 1, "errori": 1, "senza_barre": 1}
