"""The Sperimentatore's usage guard: the threshold (read by every portal user, set by an admin
only, audited) and the host guard's report (written through the CLI inside the api container,
`lab-guard threshold|report`), shown in /api/lab and on the TV «Sperimentatore» screen."""
# ruff: noqa: F811  (the fixtures of test_admin_lab, imported then requested)

import json
import uuid
from datetime import UTC, datetime

from redis.asyncio import Redis
from sqlalchemy import select
from test_admin_lab import PASSWORD, _login, _world, client, sm  # noqa: F401  (the fixtures)
from test_tv_lab_screen import _link

from smtrading import cli
from smtrading.admin.auth import hash_password
from smtrading.admin.models import AdminUser
from smtrading.agents.models import McpAuditLog
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.lab import guard
from smtrading.tv import lab_screen


async def _admin(sm) -> str:
    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    async with sm() as s:
        s.add(AdminUser(email=email, password_hash=await hash_password(PASSWORD), role="admin"))
        await s.commit()
    return email


async def _cli(sm, redis_url, *argv) -> tuple[int, str]:
    redis = Redis.from_url(redis_url)
    try:
        return await cli.run_command(cli.build_parser().parse_args(argv), sm,
                                     FakeQuoteSource(), redis)
    finally:
        await redis.aclose()


async def test_viewer_reads_admin_sets_the_threshold(sm, client):
    c, _ = client
    viewer = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    await _world(sm, viewer)
    assert (await c.get("/api/lab/guard")).status_code == 401
    await _login(c, viewer)
    r = await c.get("/api/lab/guard")
    assert r.status_code == 200, r.text
    assert r.json()["threshold"] == 70 and r.json()["state"] is None
    c.headers["X-CSRF-Token"] = c.cookies["smt_csrf"]
    assert (await c.put("/api/lab/guard", json={"threshold": 80})).status_code == 403

    await c.post("/api/auth/logout")
    c.cookies.clear()
    await _login(c, await _admin(sm))
    c.headers["X-CSRF-Token"] = c.cookies["smt_csrf"]
    r = await c.put("/api/lab/guard", json={"threshold": 85})
    assert r.status_code == 200, r.text
    assert r.json()["threshold"] == 85
    for bad in (29, 101):
        r = await c.put("/api/lab/guard", json={"threshold": bad})
        assert r.status_code == 400, r.text
    for bad in ("x", 70.5, True, None):
        assert (await c.put("/api/lab/guard", json={"threshold": bad})).status_code in (400, 422)
    assert (await c.get("/api/lab/guard")).json()["threshold"] == 85
    assert (await c.get("/api/lab")).json()["guard"]["threshold"] == 85
    async with sm() as s:
        rows = list(await s.scalars(select(McpAuditLog.params)
                                    .where(McpAuditLog.method == "admin:lab_guard")))
    assert len(rows) == 1 and rows[0]["threshold"] == 85 and rows[0]["previous"] == 70
    assert rows[0]["five_hour_threshold"] == 95 and rows[0]["previous_five_hour"] == 95


async def test_admin_sets_the_five_hour_threshold(sm, client):
    c, _ = client
    await _world(sm, f"viewer-{uuid.uuid4().hex[:8]}@example.com")
    await _login(c, await _admin(sm))
    c.headers["X-CSRF-Token"] = c.cookies["smt_csrf"]
    g = (await c.get("/api/lab/guard")).json()
    assert g["five_hour_threshold"] == 95
    assert (g["five_hour_threshold_min"], g["five_hour_threshold_max"]) == (50, 100)
    r = await c.put("/api/lab/guard", json={"five_hour_threshold": 90})
    assert r.status_code == 200, r.text
    assert r.json()["five_hour_threshold"] == 90 and r.json()["threshold"] == 70
    r = await c.put("/api/lab/guard", json={"threshold": 80, "five_hour_threshold": 85})
    assert r.status_code == 200, r.text
    assert (r.json()["threshold"], r.json()["five_hour_threshold"]) == (80, 85)
    for bad in ({"five_hour_threshold": 49}, {"five_hour_threshold": 101}, {},
                {"threshold": 80, "five_hour_threshold": 40}):
        assert (await c.put("/api/lab/guard", json=bad)).status_code == 400, bad
    for bad in ({"five_hour_threshold": "x"}, {"five_hour_threshold": 90.5}):
        assert (await c.put("/api/lab/guard", json=bad)).status_code in (400, 422)
    g = (await c.get("/api/lab/guard")).json()
    assert (g["threshold"], g["five_hour_threshold"]) == (80, 85)
    async with sm() as s:
        rows = list(await s.scalars(select(McpAuditLog.params)
                                    .where(McpAuditLog.method == "admin:lab_guard")
                                    .order_by(McpAuditLog.id)))
    assert [(r["threshold"], r["previous"], r["five_hour_threshold"], r["previous_five_hour"])
            for r in rows] == [(70, 70, 90, 95), (80, 70, 85, 90)]


async def test_the_host_guard_reads_the_threshold_and_reports(sm, client, redis_url):
    c, _ = client
    viewer = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    await _world(sm, viewer)
    code, out = await _cli(sm, redis_url, "lab-guard", "threshold")
    assert code == 0 and json.loads(out) == {"threshold": 70, "five_hour_threshold": 95}
    async with sm() as s:
        await guard.store_threshold(s, 75)
        await s.commit()
    assert json.loads((await _cli(sm, redis_url, "lab-guard", "threshold"))[1]) == {
        "threshold": 75, "five_hour_threshold": 95}
    async with sm() as s:
        await guard.store_settings(s, {"five_hour_threshold": 90})
        await s.commit()
    assert json.loads((await _cli(sm, redis_url, "lab-guard", "threshold"))[1]) == {
        "threshold": 75, "five_hour_threshold": 90}

    now = datetime.now(UTC).isoformat()
    report = {"week_pct": 77.5, "week_resets_at": "2026-12-11T09:00:00+00:00",
              "five_hour_pct": 12, "fetched_at": now, "state": "pausa",
              "reason": "settimana 78% ≥ 75%", "paused_for": "week"}
    code, out = await _cli(sm, redis_url, "lab-guard", "report", "--state", json.dumps(report))
    assert code == 0, out
    assert json.loads(out)["state"] == "pausa"
    code, out = await _cli(sm, redis_url, "lab-guard", "report", "--state", '{"week_pct": 300}')
    assert code == 1 and "week_pct" in out
    code, out = await _cli(sm, redis_url, "lab-guard", "report", "--state", "not json")
    assert code == 1

    await _login(c, viewer)
    g = (await c.get("/api/lab")).json()["guard"]
    assert g["threshold"] == 75 and g["week_pct"] == 77.5 and g["state"] == "pausa"
    assert g["since"] and g["stale"] is False and g["data_old"] is False
    assert g["reason"] == "settimana 78% ≥ 75%" and g["paused_for"] == "week"

    lab_screen.clear_cache()
    token = await _link(sm, viewer)
    tv = (await c.get("/api/tv-display/lab", headers={"X-SMT-TV-Token": token})).json()
    assert tv["guard"] == {"threshold": 75, "week_pct": 77.5, "state": "pausa",
                           "since": g["since"], "stale": False, "data_old": False,
                           "five_hour_threshold": 90, "five_hour_pct": 12,
                           "five_hour_resets_at": None, "paused_for": "week"}
