"""«Fiume dei flussi»: GET /api/flow/exchanges and the exchanges between agents in the map
and the summary. Paperclip mocked with respx (GET only): the agents' audit and the issues
list, cached (one read per minute at most), the key and the texts never in an answer, the
`/activity` list when the audit is refused, Paperclip down or not configured → 200 and
«scambi non disponibili». Admin only."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from test_admin_users import _app_routes, env  # noqa: F401  (env: the fixture)

from smtrading.agents.models import Agent
from smtrading.flow import cache as flow_cache
from smtrading.flow.summary import today_start

BASE = "https://paperclip.example.test"
CID = "comp-1"
KEY = "pcp_board_CANARY0002"
API = f"{BASE}/api/companies/{CID}"
FIX = json.loads((Path(__file__).parents[1] / "fixtures" / "paperclip" / "exchanges.json")
                 .read_text())


@pytest.fixture(autouse=True)
def _fresh_caches():
    flow_cache.clear_all()
    yield
    flow_cache.clear_all()


async def _setup(env):  # noqa: F811
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    ids = {}
    async with env.sm() as s:
        for name in ("CEO SMTrading", "Portfolio Manager", "Risk Manager"):
            a = Agent(name=name, token_prefix=name[:3].lower() + "x" * 5, token_hash="x")
            s.add(a)
            await s.flush()
            ids[name] = f"agent:{a.id}"
        await s.commit()
    r = await c.put("/api/paperclip/config", json={
        "base_url": BASE, "company_id": CID, "board_key": KEY, "enabled": True,
        "agent_map": {}})
    assert r.status_code == 200, r.text
    return c, ids


def _rows(now: datetime) -> list[dict]:
    """The fixture's rows, moved to the last 14 minutes (same order, one minute apart; the
    comment right after the handoff stays one second after it)."""
    rows = sorted(FIX["rows"], key=lambda r: r["createdAt"])
    out, at = [], {}
    for i, r in enumerate(rows):
        at[r["id"]] = now - timedelta(minutes=14) + timedelta(minutes=i)
    at["a7"] = at["a6"] + timedelta(seconds=1)
    for r in rows:
        out.append({**r, "createdAt": at[r["id"]].isoformat().replace("+00:00", "Z")})
    return out


def _mock(router, now, *, audit_status=200):
    rows = _rows(now)
    router.get(f"{API}/agents").mock(return_value=httpx.Response(200, json=FIX["agents"]))
    router.get(f"{API}/heartbeat-runs").mock(return_value=httpx.Response(200, json=[]))
    issues = router.get(f"{API}/issues").mock(
        return_value=httpx.Response(200, json=FIX["issues"]))

    def audit(request: httpx.Request) -> httpx.Response:
        if audit_status != 200:
            return httpx.Response(audit_status, json={"error": "forbidden"})
        action = request.url.params.get("action")
        return httpx.Response(200, json={"items": [r for r in rows if r["action"] == action],
                                         "nextCursor": None})

    audit_route = router.get(f"{API}/audit/agent-actions").mock(side_effect=audit)
    activity = router.get(f"{API}/activity").mock(
        return_value=httpx.Response(200, json=list(reversed(rows))))
    return issues, audit_route, activity


async def test_exchanges_map_and_summary(env):  # noqa: F811
    c, ids = await _setup(env)
    ceo, pm, rm = ids["CEO SMTrading"], ids["Portfolio Manager"], ids["Risk Manager"]
    now = datetime.now(UTC)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        issues, audit, activity = _mock(router, now)
        r = await c.get("/api/flow/exchanges")
        assert r.status_code == 200, r.text
        again = await c.get("/api/flow/exchanges")
        m = await c.get("/api/flow/map")
        s = await c.get("/api/flow/summary", params={"window": 15})
        t = await c.get("/api/flow/summary", params={"window": "today"})
        tools = await c.get("/api/flow/tools", params={"window": 15})
        # one read for all of them (cached), the audit once per action, never /activity
        assert issues.call_count == 1 and audit.call_count == 3 and activity.call_count == 0
        actions = sorted(x.request.url.params["action"] for x in audit.calls)
        assert actions == ["issue.comment_added", "issue.created", "issue.updated"]
        assert all(x.request.url.params.get("from") for x in audit.calls)
        assert all(x.request.method == "GET" for x in router.calls)
        q = issues.calls[0].request.url.params
        assert q.get("updatedSince") and q.get("view") == "compact"
    assert again.json() == r.json()
    body = r.json()
    assert set(body) == {"available", "note", "read_at", "exchanges", "links"}
    assert body["available"] is True and body["note"] is None
    got = [(e["id"], e["path"], e["act_it"], e["issue"]) for e in body["exchanges"]]
    assert got == [("pc:a1", [ceo, pm], "compito", "SAN-599"),
                   ("pc:a11", [pm, ceo], "compito", "SAN-600"),
                   ("pc:a2", [pm, ceo], "risposta", "SAN-599"),
                   ("pc:a3", [ceo, pm], "commento", "SAN-599"),
                   ("pc:a6", [pm, rm], "passaggio", "SAN-610")]
    assert sorted(map(sorted, body["links"])) == sorted(sorted(p) for p in ([ceo, pm], [pm, rm]))
    everything = r.text + m.text + s.text + t.text + tools.text
    assert "CANARY" not in everything and KEY not in everything

    links = m.json()["links"]
    for a, b in body["links"]:
        assert [a, b] in links  # the agent ↔ agent link family, only the pairs that talked
    assert not any(a.startswith("agent:") and b.startswith("agent:") and {a, b} == {ceo, rm}
                   for a, b in links)

    # «oggi» from 00:00 in Rome: all of them, unless the test runs just after midnight
    after_midnight = today_start(now, "Europe/Rome") <= now - timedelta(minutes=14)
    for summary in (s.json(), t.json()) if after_midnight else (s.json(),):
        key = "|".join(sorted([ceo, pm]))
        assert summary["links"][key]["calls"] == 4
        assert {x["tool"] for x in summary["links"][key]["top_tools"]} == {
            "compito", "risposta", "commento"}
        assert summary["head"]["calls_per_min"] == 0  # not MCP calls
    assert tools.json()["links"]["|".join(sorted([pm, rm]))][0]["tool"] == "passaggio"


async def test_activity_list_when_the_audit_is_refused(env):  # noqa: F811
    c, _ = await _setup(env)
    now = datetime.now(UTC)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        _, _, activity = _mock(router, now, audit_status=403)
        r = await c.get("/api/flow/exchanges")
        assert activity.call_count == 1
        assert activity.calls[0].request.url.params.get("entityType") == "issue"
    assert r.status_code == 200 and r.json()["available"] is True
    assert [e["id"] for e in r.json()["exchanges"]] == ["pc:a1", "pc:a11", "pc:a2", "pc:a3",
                                                        "pc:a6"]
    assert "CANARY" not in r.text


async def test_paperclip_down_or_not_configured(env):  # noqa: F811
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    r = await c.get("/api/flow/exchanges")
    assert r.status_code == 200
    assert r.json()["available"] is False and r.json()["exchanges"] == []
    assert "scambi non disponibili" in r.json()["note"]

    c, _ = await _setup(env)
    flow_cache.clear_all()
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get(f"{API}/agents").mock(return_value=httpx.Response(200, json=FIX["agents"]))
        router.get(f"{API}/heartbeat-runs").mock(return_value=httpx.Response(200, json=[]))
        router.get(f"{API}/issues").mock(return_value=httpx.Response(503))
        r = await c.get("/api/flow/exchanges")
        m = await c.get("/api/flow/map")
        s = await c.get("/api/flow/summary")
    assert r.status_code == 200 and m.status_code == 200 and s.status_code == 200
    assert r.json()["available"] is False and "scambi non disponibili" in r.json()["note"]
    assert KEY not in r.text


async def test_viewer_is_refused(env):  # noqa: F811
    email, _ = await env.add_user("viewer")
    c = await env.client(email)
    assert (await c.get("/api/flow/exchanges")).status_code == 403
