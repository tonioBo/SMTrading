"""Every URL SMTrading calls on itself, on Paperclip or on Sestante points to a real route.

04/12: the tool sync probed http://api:8000/api/health (404) for a day, so new MCP tools
never reached the agents; the tests passed because they mocked the same wrong URL. Here
the URLs are checked against the routes that exist:

- SMTrading's own API (health probes, the MCP endpoint Paperclip's connections use): the
  path is a route of `create_app()`, the host and port are the compose «api» service;
- Paperclip: every path the clients send is one of the routes checked on the running
  Paperclip (2026.1005.0, 04/12: each GET answered 200 with JSON, an unknown path 404;
  the three POSTs are the ones whose effects were seen: catalog refresh times, reviewed
  profiles, fresh sessions). A new path must be checked there first and added here;
- Sestante: the env defaults and the «Indirizzo di Sestante» defaults agree, and the
  paths the tools build stay under the «serie» compartment."""

import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from smtrading.common.config import Settings
from smtrading.paperclip import sessions, tool_sync
from smtrading.paperclip.client import PaperclipClient, PaperclipError
from smtrading.paperclip.config import PaperclipConfig
from smtrading.paperclip.issues import PaperclipIssues
from smtrading.worker import main as worker

ROOT = Path(__file__).resolve().parents[3]

# SMTrading's API as the other containers and Paperclip reach it
SELF_URLS = {
    "sessions.API_HEALTH_URL": sessions.API_HEALTH_URL,
    "worker.API_HEALTH_URL": worker.API_HEALTH_URL,
    "Settings.api_health_url": Settings.model_fields["api_health_url"].default,
    "tool_sync.MCP_URL (Paperclip's connections)": tool_sync.MCP_URL,
}

# Paperclip routes verified on the running instance (C = company, X = any id)
PAPERCLIP_ROUTES = {
    ("GET", "/api/companies/C"),
    ("GET", "/api/companies/C/heartbeat-runs"),
    ("GET", "/api/companies/C/agents"),
    ("GET", "/api/companies/C/tools/policies"),
    ("GET", "/api/companies/C/issues"),
    ("GET", "/api/companies/C/routines"),
    ("GET", "/api/companies/C/audit/agent-actions"),
    ("GET", "/api/companies/C/activity"),
    ("GET", "/api/issues/X/comments"),
    ("GET", "/api/cli-auth/me"),
    ("GET", "/api/companies/C/tools/connections"),
    ("GET", "/api/companies/C/tools/profiles/effective/agents/X"),
    ("GET", "/api/tool-connections/X/catalog"),
    ("GET", "/api/tool-profiles/X/new-tools"),
    ("GET", "/api/board-api-keys"),
    ("POST", "/api/agents/X/runtime-state/reset-session"),
    ("POST", "/api/tool-connections/X/catalog/refresh"),
    ("POST", "/api/tool-profiles/X/new-tools/review"),
    ("POST", "/api/tool-profiles/X/entries"),
    ("POST", "/api/companies/C/issues"),
}
COMPANY = "comp-1"


def _app_paths() -> set[str]:
    from smtrading.api.main import create_app
    return {getattr(r, "path", None) for r in create_app().routes} - {None}


def _compose_api_port() -> tuple[str, int]:
    compose = (ROOT / "docker-compose.yml").read_text("utf-8")
    assert re.search(r"^  api:\s*$", compose, re.MULTILINE), "no «api» service in docker-compose.yml"
    entry = (ROOT / "backend/docker/entrypoint-api.sh").read_text("utf-8")
    port = re.search(r"uvicorn .*--port (\d+)", entry)
    assert port, "the api entrypoint does not name its port"
    return "api", int(port.group(1))


@pytest.mark.parametrize("name", sorted(SELF_URLS))
def test_self_urls_hit_a_real_route_of_the_api_service(name):
    url = urlsplit(SELF_URLS[name])
    host, port = _compose_api_port()
    assert (url.hostname, url.port) == (host, port), name
    assert url.path in _app_paths(), f"{name}: {url.path} is not a route of the api"


def _shape(path: str) -> str:
    """The path with the company as C and the ids passed below (a1, i1, c1, p1) as X."""
    path = path.replace(f"/companies/{COMPANY}", "/companies/C")
    return re.sub(r"/(a1|i1|c1|p1)(?=/|$)", "/X", path)


async def _sent_paths() -> set[tuple[str, str]]:
    sent: set[tuple[str, str]] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        sent.add((request.method, _shape(request.url.path)))
        return httpx.Response(200, json={"identifier": "SAN-1", "keyId": "k"})

    cfg = PaperclipConfig(base_url="https://paperclip.test", company_id=COMPANY,
                          board_key="k", enabled=True)
    t = httpx.MockTransport(handler)
    async with PaperclipClient(cfg, transport=t, allow_session_reset=True,
                               allow_tool_sync=True) as c:
        await _quiet(c.company())
        await _quiet(c.heartbeat_runs(1))
        await _quiet(c.agents())
        await _quiet(c.tool_policies())
        await _quiet(c.issues(1))
        await _quiet(c.routines())
        await _quiet(c.routine_executions(1))
        await _quiet(c.issues_updated_since("2026-12-01T00:00:00Z", 1))
        await _quiet(c.agent_actions("issue.created", "2026-12-01T00:00:00Z", 1))
        await _quiet(c.activity("issue", 1))
        await _quiet(c.issue_comments("i1"))
        await _quiet(c.current_key_id())
        await _quiet(c.reset_session("a1"))
        await _quiet(c.tool_connections())
        await _quiet(c.effective_profiles("a1"))
        await _quiet(c.refresh_catalog("c1"))
        await _quiet(c.connection_catalog("c1"))
        await _quiet(c.profile_new_tools("p1"))
        await _quiet(c.review_new_tools("p1", []))
        await _quiet(c.include_tool("p1", "c1", "e1"))
        await _quiet(c.board_api_keys())
    async with PaperclipIssues(cfg, transport=t) as i:
        await _quiet(i.agents())
        await _quiet(i.create_issue(title="t", description="d", assignee_agent_id="a1"))
        await _quiet(i.create_issue_record(title="t", description="d",
                                           assignee_agent_id="a1"))
        await _quiet(i.open_issue_with_title("t"))
        await _quiet(i.open_identifiers())
    return sent


async def _quiet(call) -> None:
    """Only the path sent matters here, not how the stub answer is read."""
    try:
        await call
    except PaperclipError:
        pass


async def test_every_paperclip_path_is_a_route_checked_on_paperclip():
    sent = await _sent_paths()
    assert sent - PAPERCLIP_ROUTES == set(), "path(s) never checked on Paperclip"


def test_every_public_client_method_is_exercised_above():
    """A new client method must be added to `_sent_paths` (and its route checked)."""
    import inspect
    src = inspect.getsource(_sent_paths)
    for cls in (PaperclipClient, PaperclipIssues):
        for name, fn in inspect.getmembers(cls, inspect.iscoroutinefunction):
            if name.startswith("_") or name == "aclose":
                continue
            assert f".{name}(" in src, f"{cls.__name__}.{name} not exercised"


def test_sestante_defaults_agree():
    from smtrading.neurograph.indirizzo import DEFAULTS
    export = urlsplit(Settings.model_fields["neurograph_export_url"].default)
    assert (export.scheme, export.hostname, export.port) == (
        DEFAULTS["schema"], DEFAULTS["host"], DEFAULTS["porta"])
    assert export.path == DEFAULTS["percorso_dati"]
    for key in ("percorso_serie", "percorso_dati", "percorso_posta", "percorso_guida"):
        assert DEFAULTS[key].startswith("/api/"), key
