"""«Schermo TV» → «Sperimentatore»: the Laboratorio read by a display link only (no portal
session), read only, the same for every user; strategies by state with their key metrics,
the latest trials in one line (never a traceback, never the code), last night and the next
one, the cage."""
# ruff: noqa: F811  (the fixtures of test_admin_lab, imported then requested)

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from test_admin_lab import CODE, _login, _world, client, sm  # noqa: F401  (the fixtures)

from smtrading.admin.models import AdminUser
from smtrading.agents.models import Agent
from smtrading.backtest.models import Backtest, BacktestStatus
from smtrading.lab import nightly
from smtrading.lab.models import LabNight
from smtrading.tv import lab_screen
from smtrading.tv import link as tvlink
from smtrading.tv import service as tv

TRACEBACK = ("RUN_ERROR: Traceback (most recent call last):\n"
             '  File "/job/strategy.py", line 3, in signals\n'
             "    return 1 / 0\n"
             "ZeroDivisionError: division by zero\n")


async def _link(sm, email: str) -> str:
    async with sm() as s:
        user = await s.scalar(select(AdminUser).where(AdminUser.email == email))
        d = await tv.get_display(s, user.id, lock=True)
        tv.rotate_link(d)
        token = tvlink.token_for(d.link_id, d.link_secret_encrypted)
        await s.commit()
    return token


async def _traceback_run(sm, ref: str) -> uuid.UUID:
    async with sm() as s:
        agent = await s.scalar(select(Agent).where(Agent.name == "Sperimentatore"))
        bt = Backtest(agent_id=agent.id, strategy="lab", symbols=["AAPL"], timeframe="1d",
                      start=datetime(2024, 1, 2, tzinfo=UTC), end=datetime(2025, 1, 2, tzinfo=UTC),
                      initial_cash=Decimal(4000), params={"lab_ref": ref, "kind": "sviluppo"},
                      status=BacktestStatus.failed, warnings=[], error=TRACEBACK,
                      created_at=datetime.now(UTC) + timedelta(seconds=5))
        s.add(bt)
        await s.commit()
        return bt.id


async def test_the_lab_screen_needs_the_display_link_and_is_read_only(sm, client):
    c, _ = client
    lab_screen.clear_cache()
    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    await _world(sm, email)
    assert (await c.get("/api/tv-display/lab")).status_code == 401
    r = await c.get("/api/tv-display/lab", headers={"X-SMT-TV-Token": "junk"})
    assert r.status_code == 401
    await _login(c, email)  # a portal session is not a display link
    assert (await c.get("/api/tv-display/lab")).status_code == 401
    token = await _link(sm, email)
    for method in ("post", "put", "delete"):
        r = await getattr(c, method)("/api/tv-display/lab", headers={"X-SMT-TV-Token": token})
        assert r.status_code == 405, method


async def test_the_lab_screen_data(sm, client):
    c, app = client
    lab_screen.clear_cache()
    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    w = await _world(sm, email)
    tb = await _traceback_run(sm, w["c"])
    async with sm() as s:
        s.add(LabNight(ref=w["b"], day=date(2026, 12, 4), status="ok"))
        await s.commit()
    await app.state.redis.set(nightly.QUEUE_KEY, json.dumps({"queued": 1, "at": "x"}))
    token = await _link(sm, email)

    r = await c.get("/api/tv-display/lab", headers={"X-SMT-TV-Token": token})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"screen", "now", "groups", "runs", "night", "next_night",
                         "night_running", "cage", "slots_free", "slots", "laboratorio", "prove",
                         "notes", "guard"}
    assert body["screen"] == "lab"

    groups = body["groups"]
    assert [g["key"] for g in groups] == ["in_prova", "attive", "scartate"]
    by = {g["key"]: g for g in groups}
    assert [x["ref"] for x in by["in_prova"]["items"]] == [w["c"]]
    assert [x["ref"] for x in by["attive"]["items"]] == [w["a"]]
    assert [x["ref"] for x in by["scartate"]["items"]] == [w["b"]]
    assert by["attive"]["count"] == 1 and by["attive"]["more"] == 0
    a = by["attive"]["items"][0]
    assert set(a) == {"ref", "status", "description", "over_cap", "criteria", "development",
                      "holdout", "nights_without_signals", "reason"}
    assert a["status"] == "sperimentale" and a["criteria"]["closed_trades"] == 0
    assert a["development"] == {"status": "completed", "metrics": {"total_return_pct": "4.2"},
                                "reason": None}
    b = by["scartate"]["items"][0]
    assert b["status"] == "ritirata" and b["reason"] == "due notti senza segnali"
    cc = by["in_prova"]["items"][0]
    assert cc["development"]["status"] == "failed"
    assert cc["development"]["reason"] == "ZeroDivisionError: division by zero"

    runs = {x["id"]: x for x in body["runs"]}
    assert set(runs[str(tb)]) == {"id", "ref", "kind", "status", "at", "metrics", "reason",
                                  "lookahead"}
    assert runs[str(tb)]["reason"] == "ZeroDivisionError: division by zero"
    assert runs[str(w["bad"])]["lookahead"] == "sbirciata"
    assert runs[str(w["bad"])]["reason"].startswith("Il segnale di AAPL")
    assert runs[str(w["dev"])]["metrics"] == {"total_return_pct": "4.2"}
    assert body["runs"][0]["id"] == str(tb)  # newest first
    assert len(body["runs"]) <= lab_screen.RUNS_MAX

    text = json.dumps(body)
    assert "Traceback" not in text and "strategy.py" not in text  # never a traceback
    assert CODE.strip() not in text and w["sha"] not in text  # never the code

    night = body["night"]
    assert night["day"] == "2026-12-04"
    assert night["counts"] == {"ok": 1, "errore": 1, "gabbia_ferma": 0}
    assert {(x["ref"], x["status"]) for x in night["items"]} == {(w["a"], "errore"),
                                                                 (w["b"], "ok")}
    err = next(x for x in night["items"] if x["status"] == "errore")
    assert err["message"] == "ZeroDivisionError: division by zero"
    assert datetime.fromisoformat(body["next_night"]) > datetime.now(UTC)
    assert isinstance(body["night_running"], bool)

    cage = body["cage"]
    assert set(cage) == {"status", "summary", "up", "queued_jobs"}
    assert cage["up"] is True and cage["queued_jobs"] == 1 and cage["status"] in (
        "ok", "attenzione")
    assert body["slots_free"] == 4 and body["slots"] == 5
    assert body["laboratorio"]["name"] == "Laboratorio"
    assert Decimal(body["laboratorio"]["equity_eur"]) == Decimal(20000)
    assert body["laboratorio"]["positions"] == 0
    assert body["guard"] == {"threshold": 70, "week_pct": None, "state": None, "since": None,
                             "stale": True, "data_old": True, "five_hour_threshold": 95,
                             "five_hour_pct": None, "five_hour_resets_at": None,
                             "paused_for": None}


async def test_an_empty_lab(sm, client):
    c, _ = client
    lab_screen.clear_cache()
    from smtrading.admin.auth import hash_password

    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    async with sm() as s:
        s.add(AdminUser(email=email, password_hash=await hash_password("x" * 20), role="viewer"))
        await s.commit()
    token = await _link(sm, email)
    body = (await c.get("/api/tv-display/lab", headers={"X-SMT-TV-Token": token})).json()
    assert [g["count"] for g in body["groups"]] == [0, 0, 0]
    assert body["runs"] == [] and body["night"] is None and body["laboratorio"] is None
    assert body["cage"]["up"] is None
