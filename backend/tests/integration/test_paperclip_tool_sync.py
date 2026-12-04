"""The agents' Paperclip tool profiles kept in step with SMTrading's catalog
(`paperclip.tool_sync`): on a catalog fingerprint change, before the sessions are reset,
each agent with a role gets its connection catalog refreshed and its pending new tools
reviewed (role tools allowed, the others kept blocked); role tools still missing are
reported once. A tool connection in health «error» gets one refresh and one warning, and
is flagged on «Salute del sistema». Paperclip is mocked (respx), never called."""

import asyncio
import json
import re
import uuid
from datetime import UTC, datetime

import httpx
import pytest
import respx
from sqlalchemy import delete, make_url, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from conftest import run_migrations
from smtrading.admin.system_health import paperclip_reader_section
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.mcp.roles import ROLE_TOOLS, role_of
from smtrading.paperclip.client import GetOnlyTransport
from smtrading.paperclip.config import save_config
from smtrading.paperclip.reader import PaperclipReader
from smtrading.paperclip.sessions import load_sessions
from smtrading.paperclip.tool_sync import health_reasons, load_health, sync_warning
from smtrading.risk.models import AppSetting
from smtrading.telegram.models import TelegramOutbox

BASE = "https://paperclip.example.test"
CID = "comp-1"
KEY = "pcp_board_CANARY0007"
API = f"{BASE}/api/companies/{CID}"
RESET = rf"^{BASE}/api/agents/(?P<aid>[^/]+)/runtime-state/reset-session$"
EFFECTIVE = rf"^{API}/tools/profiles/effective/agents/(?P<aid>[^/]+)$"
REFRESH = rf"^{BASE}/api/tool-connections/(?P<cid>[^/]+)/catalog/refresh$"
CATALOG = rf"^{BASE}/api/tool-connections/(?P<cid>[^/]+)/catalog$"
NEW_TOOLS = rf"^{BASE}/api/tool-profiles/(?P<pid>[^/]+)/new-tools$"
REVIEW = rf"^{BASE}/api/tool-profiles/(?P<pid>[^/]+)/new-tools/review$"
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

MA, NOTIFIER = "market_analyst", "notifier"
AGENTS = [{"id": "a1", "name": "Market Analyst", "status": "idle"},
          {"id": "a2", "name": "Notifier", "status": "idle"},
          {"id": "a3", "name": "Demo agent", "status": "idle"}]  # no role: left alone


async def _admin_sql(pg_url: str, sql: str) -> None:
    engine = create_async_engine(make_url(pg_url).set(database="postgres"),
                                 isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(sql))
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def sync_db(pg_url):
    name = f"t_pcts_{uuid.uuid4().hex}"
    asyncio.run(_admin_sql(pg_url, f'CREATE DATABASE "{name}"'))
    url = make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    run_migrations(url)
    yield url
    asyncio.run(_admin_sql(pg_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def sm(sync_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", sync_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    get_settings.cache_clear()
    engine = make_engine(sync_db)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        await s.execute(delete(AppSetting).where(AppSetting.key.in_(
            ["paperclip", "paperclip_state", "paperclip_sessions", "paperclip_connections"])))
        await s.execute(text("delete from telegram_outbox"))
        await s.commit()
    async with maker() as s:
        await save_config(s, base_url=BASE, company_id=CID, board_key=KEY, enabled=True,
                          agent_map={}, by="test")
        await s.commit()
    yield maker
    await engine.dispose()


def _reader(sm, fp: str):
    async def fingerprint() -> str:
        return fp
    return PaperclipReader(sm, clock=lambda: NOW, fingerprint=fingerprint)


def _respx():
    return respx.mock(assert_all_mocked=True, assert_all_called=False)


class FakePaperclip:
    """Profiles p-<agent> on one shared connection c1; the catalog has one entry per
    tool name (`e-<name>`); `included` holds the profile's include entries, `pending`
    the new tools waiting for a review (they leave it on review, `allow` includes them)."""

    def __init__(self, included: dict[str, set[str]], pending: dict[str, set[str]],
                 connections: list[dict] | None = None, named_entries: bool = True) -> None:
        self.included, self.pending = included, pending
        self.connections = connections or []
        self.named_entries = named_entries
        self.reviews: dict[str, list[dict]] = {}
        self.fail_effective: set[str] = set()
        self.clear_on_refresh = False
        self.policies: list[dict] = []
        self.extra: dict[str, list[dict]] = {}  # agent id -> profiles listed before p-<id>
        self.profile_name = "SMTrading"
        self.not_in_catalog: set[str] = set()  # role tools the connection does not offer

    def mock(self, router, agents=None):
        for path in ("heartbeat-runs", "routines", "issues"):
            router.get(f"{API}/{path}").mock(return_value=httpx.Response(200, json=[]))
        router.get(f"{API}/tools/policies").mock(
            side_effect=lambda req: httpx.Response(200, json=self.policies))
        router.get(API).mock(return_value=httpx.Response(200, json={"id": CID}))
        router.get(f"{BASE}/api/cli-auth/me").mock(return_value=httpx.Response(200, json={}))
        router.get(f"{API}/agents").mock(return_value=httpx.Response(
            200, json=AGENTS if agents is None else agents))
        router.get(f"{API}/tools/connections").mock(
            side_effect=lambda req: httpx.Response(200, json={"connections": self.connections}))
        router.get(url__regex=EFFECTIVE).mock(side_effect=self._effective)
        router.post(url__regex=REFRESH).mock(side_effect=self._refresh)
        router.get(url__regex=CATALOG).mock(side_effect=lambda req, cid: httpx.Response(
            200, json={"entries": [{"id": f"e-{n}", "toolName": n}
                                   for n in sorted(set().union(*ROLE_TOOLS.values()))
                                   if n not in self.not_in_catalog]}))
        router.get(url__regex=NEW_TOOLS).mock(side_effect=lambda req, pid: httpx.Response(
            200, json={"tools": [{"catalogEntryId": f"e-{n}", "toolName": n}
                                 for n in sorted(self.pending.get(pid, ()))]}))
        router.post(url__regex=REVIEW).mock(side_effect=self._review)
        router.post(url__regex=r".*/api/tool-profiles/(?P<pid>[^/]+)/entries$").mock(
            side_effect=self._include)
        return router.post(url__regex=RESET).mock(
            return_value=httpx.Response(200, json={"sessionId": None}))

    def _effective(self, request, aid):
        if aid in self.fail_effective:
            return httpx.Response(503)
        pid = f"p-{aid}"
        extra = self.extra.get(aid, [])
        if pid not in self.included:
            return httpx.Response(200, json={"profiles": [{"id": "global", "entries": []},
                                                          *extra]})
        entries = [{"catalogEntryId": f"e-{n}", "effect": "include",
                    **({"toolName": n} if self.named_entries else {})}
                   for n in sorted(self.included[pid])]
        return httpx.Response(200, json={"profiles": [
            {"id": "global", "entries": []}, *extra,
            {"id": pid, "name": self.profile_name, "metadata": {"connectionId": "c1"},
             "defaultAction": "deny", "entries": entries}]})

    def _refresh(self, request, cid):
        if self.clear_on_refresh:
            for c in self.connections:
                c["healthStatus"] = "healthy"
        return httpx.Response(200, json={"ok": True})

    def _include(self, request, pid):
        body = json.loads(request.content)
        self.included.setdefault(pid, set()).add(body["catalogEntryId"].removeprefix("e-"))
        self.includes = getattr(self, "includes", []) + [body["catalogEntryId"]]
        return httpx.Response(201, json={"id": "new"})

    def _review(self, request, pid):
        decisions = json.loads(request.content)["decisions"]
        self.reviews.setdefault(pid, []).extend(decisions)
        for d in decisions:
            name = d["catalogEntryId"].removeprefix("e-")
            self.pending.get(pid, set()).discard(name)
            if d["decision"] == "allow":
                self.included.setdefault(pid, set()).add(name)
        return httpx.Response(200, json={"reviewed": len(decisions)})


async def _alerts(sm) -> list[TelegramOutbox]:
    async with sm() as s:
        return list(await s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id)))


async def _sessions(sm) -> dict:
    async with sm() as s:
        return await load_sessions(s)


async def _seed(sm, fp="fp-old"):
    with _respx() as router:
        FakePaperclip({}, {}).mock(router)
        await _reader(sm, fp).tick()


def _paths(router, method: str, pattern: str) -> list[str]:
    return [c.request.url.path for c in router.calls
            if c.request.method == method and re.match(pattern, str(c.request.url))]


# -- transport --------------------------------------------------------------------------

async def test_transport_lets_through_the_tool_sync_writes_only_when_asked():
    with _respx() as router:
        router.post(url__startswith=BASE).mock(return_value=httpx.Response(200, json={}))
        refresh = f"{BASE}/api/tool-connections/c1/catalog/refresh"
        review = f"{BASE}/api/tool-profiles/p1/new-tools/review"
        async with httpx.AsyncClient(
                transport=GetOnlyTransport(allow_session_reset=True)) as http:
            for url in (refresh, review):
                with pytest.raises(RuntimeError, match="Paperclip: solo lettura"):
                    await http.post(url, json={})
        async with httpx.AsyncClient(transport=GetOnlyTransport(allow_tool_sync=True)) as http:
            await http.post(refresh, json={})
            await http.post(review, json={})
            for method, url in (
                    ("POST", f"{BASE}/api/agents/a1/runtime-state/reset-session"),
                    ("POST", f"{BASE}/api/tool-connections/c1/catalog"),
                    ("POST", f"{BASE}/api/tool-profiles/p1/new-tools"),
                    ("PUT", refresh), ("DELETE", review),
                    ("POST", f"{BASE}/api/tool-connections/c1/x/catalog/refresh"),
                    ("POST", f"{API}/tools/connections")):
                with pytest.raises(RuntimeError, match="Paperclip: solo lettura"):
                    await http.request(method, url, json={})
        assert router.calls.call_count == 2


# -- profiles on a catalog change -------------------------------------------------------

async def test_change_syncs_profiles_before_resetting_sessions(sm):
    await _seed(sm)
    ma, nt = set(ROLE_TOOLS[MA]), set(ROLE_TOOLS[NOTIFIER])
    fake = FakePaperclip(
        included={"p-a1": ma - {"get_market_link", "get_trend_status"},
                  "p-a2": nt - {"get_trading_halt"}},
        pending={"p-a1": {"get_market_link", "place_order"},  # get_trend_status: not new
                 "p-a2": {"get_market_link"}})
    fake.not_in_catalog = {"get_trend_status", "get_trading_halt"}  # cannot be included
    with _respx() as router:
        resets = fake.mock(router)
        await _reader(sm, "fp-new").tick()
        posts = [c.request.url.path for c in router.calls if c.request.method == "POST"]
    # one refresh of the shared connection, the reviews, then the resets; a3 untouched
    assert posts == ["/api/tool-connections/c1/catalog/refresh",
                     "/api/tool-profiles/p-a1/new-tools/review",
                     "/api/tool-profiles/p-a2/new-tools/review",
                     "/api/agents/a1/runtime-state/reset-session",
                     "/api/agents/a2/runtime-state/reset-session",
                     "/api/agents/a3/runtime-state/reset-session"]
    assert resets.call_count == 3
    assert sorted((d["catalogEntryId"], d["decision"]) for d in fake.reviews["p-a1"]) == [
        ("e-get_market_link", "allow"), ("e-place_order", "keep_blocked")]
    assert fake.reviews["p-a2"] == [{"catalogEntryId": "e-get_market_link",
                                     "decision": "keep_blocked"}]
    st = await _sessions(sm)
    assert st["fingerprint"] == "fp-new" and st["synced"] == []
    assert st["tools_missing"] == {"Market Analyst": ["get_trend_status"],
                                   "Notifier": ["get_trading_halt"]}
    assert st["sync_errors"] == {}
    texts = [a.text for a in await _alerts(sm)]
    (warning,) = [a for a in await _alerts(sm) if a.level == "warning"]
    assert warning.category == "system"
    assert warning.text == ("⚠ Strumenti degli agenti non abilitati in Paperclip\n"
                            "• Market Analyst: get_trend_status\n"
                            "• Notifier: get_trading_halt\n"
                            "Da fare: abilitarli nel profilo strumenti dell'agente in "
                            "Paperclip.")
    assert any(t.startswith("Strumenti degli agenti aggiornati") for t in texts)
    assert not any(KEY in t or "Neurograph" in t for t in texts)
    # the same catalog later: nothing is refreshed or reviewed again
    with _respx() as router:
        fake.mock(router)
        await _reader(sm, "fp-new").tick()
        assert not _paths(router, "POST", REFRESH) and not _paths(router, "POST", REVIEW)
    assert len(await _alerts(sm)) == 2


async def test_everything_enabled_sends_no_warning_and_entries_by_catalog_id(sm):
    """Include entries with only the catalog id: the names come from the catalog."""
    await _seed(sm)
    fake = FakePaperclip(included={"p-a1": set(ROLE_TOOLS[MA]) - {"get_market_link"}},
                         pending={"p-a1": {"get_market_link"}}, named_entries=False)
    with _respx() as router:
        fake.mock(router, agents=[AGENTS[0]])
        await _reader(sm, "fp-new").tick()
        assert len(_paths(router, "GET", CATALOG)) == 1
    st = await _sessions(sm)
    assert st["tools_missing"] == {} and st["sync_errors"] == {}
    assert [a.level for a in await _alerts(sm)] == ["info"]


async def test_running_agent_synced_once_while_its_reset_waits(sm):
    await _seed(sm)
    agents = [AGENTS[0], {**AGENTS[1], "status": "running"}]
    fake = FakePaperclip(included={"p-a1": set(ROLE_TOOLS[MA]),
                                   "p-a2": set(ROLE_TOOLS[NOTIFIER])},
                         pending={"p-a2": {"get_market_link"}})
    with _respx() as router:
        resets = fake.mock(router, agents=agents)
        await _reader(sm, "fp-new").tick()
        assert len(_paths(router, "POST", REVIEW)) == 1  # the running one too
    assert [c.request.url.path for c in resets.calls] == [
        "/api/agents/a1/runtime-state/reset-session"]
    assert sorted((await _sessions(sm))["synced"]) == ["a1", "a2"]
    with _respx() as router:  # still running: no new sync
        fake.mock(router, agents=agents)
        await _reader(sm, "fp-new").tick()
        assert not _paths(router, "POST", REFRESH)
        assert not _paths(router, "GET", EFFECTIVE)


async def test_a_failing_agent_never_stops_the_others_nor_the_resets(sm):
    await _seed(sm)
    fake = FakePaperclip(included={"p-a1": set(ROLE_TOOLS[MA]) - {"get_market_link"}},
                         pending={"p-a1": {"get_market_link"}})
    fake.fail_effective.add("a2")
    with _respx() as router:
        resets = fake.mock(router)
        await _reader(sm, "fp-new").tick()
    assert resets.call_count == 3
    assert fake.reviews["p-a1"] == [{"catalogEntryId": "e-get_market_link",
                                     "decision": "allow"}]
    st = await _sessions(sm)
    assert st["fingerprint"] == "fp-new"
    assert st["sync_errors"] == {"Notifier": "HTTP 503"} and st["tools_missing"] == {}
    (warning,) = [a for a in await _alerts(sm) if a.level == "warning"]
    assert "• Notifier: profilo non aggiornato (HTTP 503)" in warning.text


async def test_failed_sync_retried_on_a_later_pass_while_pending(sm):
    await _seed(sm)
    agents = [AGENTS[0], {**AGENTS[1], "status": "running"}]
    fake = FakePaperclip(included={"p-a1": set(ROLE_TOOLS[MA]),
                                   "p-a2": set(ROLE_TOOLS[NOTIFIER])}, pending={})
    fake.fail_effective.add("a1")
    with _respx() as router:
        fake.mock(router, agents=agents)
        await _reader(sm, "fp-new").tick()
    st = await _sessions(sm)
    assert st["sync_attempts"] == {"a1": 1} and st["synced"] == ["a2"]
    fake.fail_effective.clear()
    with _respx() as router:
        fake.mock(router, agents=[{**a, "status": "idle"} for a in agents])
        await _reader(sm, "fp-new").tick()
        assert [p.rsplit("/", 1)[-1] for p in _paths(router, "GET", EFFECTIVE)] == ["a1", "a1"]
    st = await _sessions(sm)
    assert st["fingerprint"] == "fp-new" and st["sync_errors"] == {}
    assert [a.level for a in await _alerts(sm)] == ["info"]


async def test_agent_without_a_bound_profile_is_reported(sm):
    await _seed(sm)
    fake = FakePaperclip(included={}, pending={})
    with _respx() as router:
        fake.mock(router, agents=[AGENTS[1]])
        await _reader(sm, "fp-new").tick()
    st = await _sessions(sm)
    assert st["sync_errors"] == {"Notifier": "nessun profilo strumenti collegato"}
    assert st["tools_missing"]["Notifier"] == sorted(ROLE_TOOLS[NOTIFIER])


# -- several SMTrading profiles, one blocked (04/12, News Analyst) ------------------------

SMT_CONNS = [
    {"id": "c-old", "name": "Market Analyst", "status": "active", "enabled": True,
     "transportConfig": {"url": "http://api:8000/mcp"}},
    {"id": "c1", "name": "News Analyst", "status": "active", "enabled": True,
     "transportConfig": {"url": "http://API:8000/mcp/"}},
    {"id": "c-ext", "name": "another server", "status": "active", "enabled": True,
     "transportConfig": {"url": "https://mcp.example.org/mcp"}},
]


def _bound(pid: str, conn: str, tools: set[str]) -> dict:
    return {"id": pid, "name": f"api:8000/mcp ({pid})", "metadata": {"connectionId": conn},
            "entries": [{"catalogEntryId": f"e-{n}", "effect": "include", "toolName": None}
                        for n in sorted(tools)]}


def _two_profiles(missing: set[str]) -> FakePaperclip:
    """a1 (Market Analyst) has, before its own profile on c1, a complete profile on c-old,
    a connection an isolation policy blocks to it, and a profile on another server."""
    ma = set(ROLE_TOOLS[MA])
    fake = FakePaperclip(included={"p-a1": ma - missing}, pending={"p-a1": set(missing)},
                         connections=[dict(c) for c in SMT_CONNS], named_entries=False)
    fake.extra["a1"] = [_bound("p-old", "c-old", ma), _bound("p-ext", "c-ext", {"other"})]
    fake.profile_name = "api:8000/mcp for the organization (4)"  # as in production
    fake.policies = [{"id": "iso-a1", "name": "Isolate Market Analyst", "enabled": True,
                      "policyType": "block",
                      "selectors": {"agentId": "a1", "connectionIds": ["c-old", "c9"]}}]
    return fake


async def test_sync_aligns_the_profile_in_use_not_the_blocked_one(sm):
    await _seed(sm)
    fake = _two_profiles({"get_news_history", "get_events_history"})
    with _respx() as router:
        fake.mock(router, agents=[AGENTS[0]])
        await _reader(sm, "fp-new").tick()
        assert _paths(router, "POST", REFRESH) == ["/api/tool-connections/c1/catalog/refresh"]
        assert _paths(router, "POST", REVIEW) == ["/api/tool-profiles/p-a1/new-tools/review"]
    assert sorted(d["catalogEntryId"] for d in fake.reviews["p-a1"]) == [
        "e-get_events_history", "e-get_news_history"]
    st = await _sessions(sm)
    assert st["tools_missing"] == {} and st["sync_errors"] == {}


async def test_sync_reports_what_the_profile_in_use_lacks(sm):
    """Before 04/12 the complete blocked profile hid this: «nothing missing»."""
    await _seed(sm)
    fake = _two_profiles(set())
    fake.included["p-a1"] -= {"get_sentiment"}  # not pending, not offered: stays missing
    fake.not_in_catalog = {"get_sentiment"}
    with _respx() as router:
        fake.mock(router, agents=[AGENTS[0]])
        await _reader(sm, "fp-new").tick()
    assert (await _sessions(sm))["tools_missing"] == {"Market Analyst": ["get_sentiment"]}


def _reader_at(sm, fp: str, at: datetime):
    async def fingerprint() -> str:
        return fp
    return PaperclipReader(sm, clock=lambda: at, fingerprint=fingerprint)


async def test_hourly_check_realigns_a_profile_that_lacks_role_tools(sm):
    from datetime import timedelta
    await _seed(sm, fp="fp")  # fingerprint stored at NOW
    fake = _two_profiles({"get_news_history"})
    with _respx() as router:  # within the hour: no check
        fake.mock(router, agents=[AGENTS[0]])
        await _reader_at(sm, "fp", NOW + timedelta(minutes=30)).tick()
        assert not _paths(router, "GET", EFFECTIVE)
    with _respx() as router:
        resets = fake.mock(router, agents=[AGENTS[0]])
        await _reader_at(sm, "fp", NOW + timedelta(minutes=61)).tick()
        assert _paths(router, "POST", REVIEW) == ["/api/tool-profiles/p-a1/new-tools/review"]
        assert [c.request.url.path for c in resets.calls] == [
            "/api/agents/a1/runtime-state/reset-session"]
    st = await _sessions(sm)
    assert st["tools_missing"] == {} and st["verified_at"] is not None
    (alert,) = await _alerts(sm)
    assert alert.level == "warning" and "Market Analyst: get_news_history" in alert.text
    assert "Sessione ripartita per: Market Analyst." in alert.text
    with _respx() as router:  # an hour later, all there: reads only
        fake.mock(router, agents=[AGENTS[0]])
        await _reader_at(sm, "fp", NOW + timedelta(minutes=125)).tick()
        assert _paths(router, "GET", EFFECTIVE)
        assert not [c for c in router.calls if c.request.method == "POST"]
    assert len(await _alerts(sm)) == 1


async def test_hourly_check_warns_once_for_a_tool_it_cannot_enable(sm):
    from datetime import timedelta
    await _seed(sm, fp="fp")
    fake = _two_profiles(set())
    fake.included["p-a1"] -= {"get_sentiment"}  # not in the pending list
    fake.not_in_catalog = {"get_sentiment"}  # and not offered by the connection
    for minutes in (61, 125):
        with _respx() as router:
            fake.mock(router, agents=[AGENTS[0]])
            await _reader_at(sm, "fp", NOW + timedelta(minutes=minutes)).tick()
    st = await _sessions(sm)
    assert st["tools_missing"] == {"Market Analyst": ["get_sentiment"]}
    (warning,) = await _alerts(sm)
    assert warning.text.startswith("⚠ Strumenti degli agenti non abilitati in Paperclip")
    assert "• Market Analyst: get_sentiment" in warning.text


def test_sync_warning_lists_at_most_a_dozen_tools():
    assert sync_warning({}, {}) is None
    text = sync_warning({"Quant Researcher": [f"t{i:02d}" for i in range(15)]}, {})
    assert "t11 e altri 3" in text and "t12" not in text


# -- connection health ------------------------------------------------------------------

def _conn(status="error"):
    return {"id": "c1", "name": "SMTrading", "healthStatus": status,
            "lastError": "MCP initialize failed: 502 " + "x" * 300}


async def test_connection_in_error_one_refresh_one_warning_flagged_until_healthy(sm):
    from datetime import timedelta
    await _seed(sm)
    fake = FakePaperclip({}, {}, connections=[_conn()])
    for minutes in (0, 5):
        with _respx() as router:
            fake.mock(router)
            await _reader_at(sm, "fp-old", NOW + timedelta(minutes=minutes)).tick()
            refreshes = _paths(router, "POST", REFRESH)
        if minutes == 0:
            assert refreshes == ["/api/tool-connections/c1/catalog/refresh"]
        else:
            assert refreshes == []  # not again within RETRY_EVERY_S
    with _respx() as router:  # 15 minutes later: tried again, no new warning
        fake.mock(router)
        await _reader_at(sm, "fp-old", NOW + timedelta(minutes=16)).tick()
        assert len(_paths(router, "POST", REFRESH)) == 1
    (alert,) = await _alerts(sm)
    assert (alert.level, alert.category) == ("warning", "system")
    assert alert.text.startswith("⚠ Collegamento strumenti «SMTrading» in errore")
    assert "502" not in alert.text and KEY not in alert.text
    async with sm() as s:
        health = await load_health(s)
    (reason,) = health_reasons(health)
    assert reason.startswith("collegamento strumenti «SMTrading» in errore in Paperclip: MCP")
    assert len(health["errors"]["c1"]["error"]) == 200
    section = paperclip_reader_section(True, {"last_ok_at": NOW.isoformat()}, NOW,
                                       health_reasons(health))
    assert section["status"] == "problema"
    assert reason in section["reasons"]
    fake.connections = [_conn("healthy")]
    with _respx() as router:
        fake.mock(router)
        await _reader_at(sm, "fp-old", NOW + timedelta(minutes=20)).tick()
    async with sm() as s:
        assert (await load_health(s))["errors"] == {}
    alerts = await _alerts(sm)
    assert len(alerts) == 2 and alerts[-1].text.startswith("✅ Collegamento strumenti «SMTrading»")
    fake.connections = [_conn()]  # a new episode: a new refresh and warning
    with _respx() as router:
        fake.mock(router)
        await _reader_at(sm, "fp-old", NOW + timedelta(minutes=25)).tick()
        assert len(_paths(router, "POST", REFRESH)) == 1
    assert len(await _alerts(sm)) == 3


async def test_refresh_that_clears_the_error_says_nothing(sm):
    await _seed(sm)
    fake = FakePaperclip({}, {}, connections=[_conn()])
    fake.clear_on_refresh = True
    with _respx() as router:
        fake.mock(router)
        await _reader(sm, "fp-old").tick()
        assert len(_paths(router, "POST", REFRESH)) == 1
    assert await _alerts(sm) == []
    async with sm() as s:
        assert (await load_health(s))["errors"] == {}


async def test_connections_in_error_during_an_api_restart_are_left_alone(sm):
    """04/12: a deploy restarted the API, Paperclip marked 9 connections in error and the
    check refreshed them against the API still down (ECONNREFUSED): 9 warnings."""
    from smtrading.paperclip.reader import PaperclipReader

    async def down() -> bool:
        return False

    await _seed(sm)
    fake = FakePaperclip({}, {}, connections=[_conn()])
    with _respx() as router:
        fake.mock(router)
        reader = _reader(sm, "fp-old")
        reader._health._ready = down
        await reader.tick()
        assert _paths(router, "POST", REFRESH) == []
    assert await _alerts(sm) == []
    async with sm() as s:
        assert (await load_health(s))["errors"] == {}
    assert PaperclipReader  # the reader wires the API probe in production


async def test_connections_read_failure_is_only_recorded(sm):
    await _seed(sm)
    with _respx() as router:
        FakePaperclip({}, {}).mock(router)
        router.get(f"{API}/tools/connections").mock(return_value=httpx.Response(500))
        await _reader(sm, "fp-old").tick()
    async with sm() as s:
        health = await load_health(s)
    assert health["last_error"] == "HTTP 500" and health["errors"] == {}
    assert await _alerts(sm) == []


def test_tools_missing_warn_on_system_health():
    s = paperclip_reader_section(True, {"last_ok_at": NOW.isoformat()}, NOW, [],
                                 {"Notifier": ["get_trading_halt"]})
    assert s["status"] == "attenzione"
    assert s["reasons"] == [("Notifier: 1 strumenti del ruolo non abilitati in Paperclip "
                            "(get_trading_halt)")]


async def test_api_not_ready_postpones_the_sync_and_the_resets(monkeypatch):
    """03/12: right after a deploy SMTrading's API answered 502 and Paperclip put every
    agent's connection in «error»: with the API not ready nothing is synced or reset."""
    from datetime import UTC, datetime

    from smtrading.paperclip import sessions

    calls = []

    class NoClient:
        def __init__(self, *a, **k):
            calls.append("client")

    async def not_ready() -> bool:
        return False

    class FakeSM:
        def __call__(self):
            raise AssertionError("no database access expected before the state read")

    refresher = sessions.SessionRefresher(FakeSM(), client_factory=NoClient,
                                          clock=lambda: datetime.now(UTC), ready=not_ready)
    state = {"fingerprint": "old", "pending": None}

    async def load(session, for_update=False):
        return dict(state, done=[], attempts={}, given_up=[], waiting=[], synced=[],
                    sync_attempts={}, tools_missing={}, sync_errors={}, last_error=None)

    class Ctx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def begin(self):
            return Ctx()

    monkeypatch.setattr(sessions, "load_sessions", load)
    refresher._sm = lambda: Ctx()

    class Cfg:
        enabled, complete, unreadable = True, True, False

    await refresher.refresh(Cfg(), "new")
    assert calls == []


async def test_api_ready_probe(monkeypatch):
    import respx
    from httpx import Response

    from smtrading.paperclip import sessions

    monkeypatch.setattr(sessions.asyncio, "sleep", _no_sleep)
    # the probe's own URL (04/12: this test mocked /api/health, the route that does not
    # exist, and failed on main after the probe was corrected to /health)
    url = sessions.API_HEALTH_URL
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(return_value=Response(502))
        assert await sessions.api_ready() is False
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(return_value=Response(200))
        assert await sessions.api_ready() is True


async def _no_sleep(_s):
    return None


async def test_role_tool_neither_included_nor_pending_is_included(sm):
    """04/12: check_tradable was in the catalog but removed from the Market Analyst's
    profile; the review of new tools never saw it and the hourly check only warned."""
    from datetime import timedelta
    await _seed(sm, fp="fp")
    want = set(ROLE_TOOLS[role_of(AGENTS[0]["name"])])
    lacking = min(want)
    fake = FakePaperclip({f"p-{AGENTS[0]['id']}": want - {lacking}}, {})
    with _respx() as router:
        fake.mock(router, agents=[AGENTS[0]])
        await _reader_at(sm, "fp", NOW + timedelta(minutes=61)).tick()
    assert lacking in fake.included[f"p-{AGENTS[0]['id']}"]
    assert fake.includes == [f"e-{lacking}"]
    st = await _sessions(sm)
    assert st["tools_missing"] == {}
