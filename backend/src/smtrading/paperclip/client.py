"""Paperclip client, read-only but for one write. Board keys cannot be scoped read-only in
Paperclip, so the rule is enforced here: `GetOnlyTransport` refuses every method but GET
before any network I/O; a client built with `allow_session_reset=True` also lets through
`POST /api/agents/{id}/runtime-state/reset-session` (the agents' session refresh after an
MCP tool catalog change); one built with `allow_tool_sync=True` also lets through
`POST /api/tool-connections/{id}/catalog/refresh` and
`POST /api/tool-profiles/{id}/new-tools/review` (the agents' tool profiles kept in step
with SMTrading's catalog, `paperclip.tool_sync`). Always under the base URL's path prefix
when there is one, and nothing else. Errors are short Italian texts that never contain the
key."""

import re
from typing import Any, Self
from urllib.parse import quote

import httpx

from smtrading.common.logsetup import register_secret
from smtrading.paperclip.config import PaperclipConfig

READ_ONLY_MESSAGE = "Paperclip: solo lettura"
MAX_RUNS = 1000
_ENVELOPES = ("items", "data", "results")


def session_reset_path(prefix: str = "") -> re.Pattern[str]:
    """The reset path under `prefix` (the base URL's raw path, e.g. `/pc`)."""
    return re.compile(rf"^{re.escape(prefix.rstrip('/'))}/api/agents/[^/]+/runtime-state"
                      r"/reset-session$")


SESSION_RESET_PATH = session_reset_path()


def tool_sync_paths(prefix: str = "") -> tuple[re.Pattern[str], ...]:
    """The tool profile writes under `prefix`: catalog refresh, new tools review, an
    include entry for a role tool."""
    p = re.escape(prefix.rstrip("/"))
    return (re.compile(rf"^{p}/api/tool-connections/[^/]+/catalog/refresh$"),
            re.compile(rf"^{p}/api/tool-profiles/[^/]+/new-tools/review$"),
            re.compile(rf"^{p}/api/tool-profiles/[^/]+/entries$"))


class PaperclipError(Exception):
    """A failed read; `message` is safe to show and store (no key, no URL)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class GetOnlyTransport(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport | None = None, *,
                 allow_session_reset: bool = False, allow_tool_sync: bool = False,
                 prefix: str = "") -> None:
        self._inner = inner or httpx.AsyncHTTPTransport()
        self._posts: list[re.Pattern[str]] = []
        if allow_session_reset:
            self._posts.append(session_reset_path(prefix))
        if allow_tool_sync:
            self._posts.extend(tool_sync_paths(prefix))

    def _allowed(self, request: httpx.Request) -> bool:
        if request.method == "GET":
            return True
        # the raw (still encoded) path: an id is one segment, "%2F" included
        path = request.url.raw_path.split(b"?", 1)[0].decode("ascii", "replace")
        return request.method == "POST" and any(p.match(path) for p in self._posts)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self._allowed(request):
            raise RuntimeError(READ_ONLY_MESSAGE)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def unwrap_list(body: Any, *names: str) -> list:
    """A root list, or the list under one of `names` / the usual envelopes."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for name in (*names, *_ENVELOPES):
            if isinstance(body.get(name), list):
                return body[name]
    raise PaperclipError("risposta inattesa")


class PaperclipClient:
    def __init__(self, cfg: PaperclipConfig, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 10.0, allow_session_reset: bool = False,
                 allow_tool_sync: bool = False) -> None:
        if not cfg.complete:
            raise PaperclipError("configurazione incompleta: URL, id azienda e chiave board")
        register_secret(cfg.board_key or "")
        self._company = quote(str(cfg.company_id), safe="")
        base = str(cfg.base_url).rstrip("/")
        prefix = httpx.URL(base).raw_path.decode("ascii").rstrip("/")
        self._http = httpx.AsyncClient(
            base_url=base,
            transport=GetOnlyTransport(transport, allow_session_reset=allow_session_reset,
                                       allow_tool_sync=allow_tool_sync, prefix=prefix),
            timeout=timeout,
            headers={"Authorization": f"Bearer {cfg.board_key}", "Accept": "application/json"},
            follow_redirects=False,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("GET", path, params={
            k: v for k, v in (params or {}).items() if v is not None})

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            r = await self._http.request(method, path, **kwargs)
        except httpx.TimeoutException:
            raise PaperclipError("timeout") from None
        except httpx.HTTPError:
            raise PaperclipError("non raggiungibile") from None
        if r.status_code >= 300:  # redirects are not followed: an error too
            raise PaperclipError(f"HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise PaperclipError("risposta non JSON") from None

    def _company_path(self, tail: str) -> str:
        return f"/api/companies/{self._company}/{tail}"

    async def company(self) -> dict:
        """The company (`GET /api/companies/{id}`): `budgetMonthlyCents`,
        `spentMonthlyCents` …"""
        body = await self._get(f"/api/companies/{self._company}")
        if isinstance(body, dict) and isinstance(body.get("company"), dict):
            body = body["company"]
        if not isinstance(body, dict):
            raise PaperclipError("risposta inattesa")
        return body

    async def heartbeat_runs(self, limit: int = MAX_RUNS) -> list[dict]:
        body = await self._get(self._company_path("heartbeat-runs"), {"limit": limit})
        return [r for r in unwrap_list(body, "runs") if isinstance(r, dict)]

    async def agents(self) -> list[dict]:
        body = await self._get(self._company_path("agents"))
        return [a for a in unwrap_list(body, "agents") if isinstance(a, dict)]

    async def tool_policies(self) -> list[dict]:
        body = await self._get(self._company_path("tools/policies"))
        return [p for p in unwrap_list(body, "policies") if isinstance(p, dict)]

    async def issues(self, limit: int) -> list[dict]:
        """The company's issues (id, identifier, title, status, assigneeAgentId, createdAt,
        updatedAt), for the hand-off watchdog."""
        body = await self._get(self._company_path("issues"), {"limit": limit})
        return [i for i in unwrap_list(body, "issues") if isinstance(i, dict)]

    async def routines(self) -> list[dict]:
        """The company's routines with their triggers (cron expression, time zone)."""
        body = await self._get(self._company_path("routines"))
        return [r for r in unwrap_list(body, "routines") if isinstance(r, dict)]

    async def routine_executions(self, limit: int) -> list[dict]:
        """The latest routine execution issues (`originId` = the routine)."""
        body = await self._get(self._company_path("issues"), {
            "originKind": "routine_execution", "includeRoutineExecutions": "true",
            "limit": limit})
        return [i for i in unwrap_list(body, "issues") if isinstance(i, dict)]

    async def issues_updated_since(self, since: str, limit: int) -> list[dict]:
        """The issues touched since `since` (ISO time), compact (no plan documents)."""
        body = await self._get(self._company_path("issues"), {
            "updatedSince": since, "view": "compact", "limit": limit})
        return [i for i in unwrap_list(body, "issues") if isinstance(i, dict)]

    async def agent_actions(self, action: str, since: str, limit: int,
                            cursor: str | None = None) -> tuple[list[dict], str | None]:
        """One page of the agents' audit (`audit/agent-actions`, actors: agents) for one
        action since `since`, newest first, and the next page's cursor."""
        body = await self._get(self._company_path("audit/agent-actions"), {
            "action": action, "from": since, "limit": limit, "cursor": cursor})
        items = [r for r in unwrap_list(body, "items") if isinstance(r, dict)]
        nxt = body.get("nextCursor") if isinstance(body, dict) else None
        return items, (str(nxt) if nxt else None)

    async def activity(self, entity_type: str, limit: int) -> list[dict]:
        """The latest rows of the company's activity log for one entity type."""
        body = await self._get(self._company_path("activity"), {
            "entityType": entity_type, "limit": limit})
        return [r for r in unwrap_list(body, "items", "activity") if isinstance(r, dict)]

    async def issue_comments(self, issue_id: str) -> list[dict]:
        body = await self._get(f"/api/issues/{quote(str(issue_id), safe='')}/comments")
        return [c for c in unwrap_list(body, "comments") if isinstance(c, dict)]

    async def current_key_id(self) -> str | None:
        """The id of the key in use: `keyId` of `GET /api/cli-auth/me`."""
        body = await self._get("/api/cli-auth/me")
        key_id = body.get("keyId") if isinstance(body, dict) else None
        return str(key_id) if key_id else None

    async def reset_session(self, agent_id: str) -> Any:
        """Clears the agent's Paperclip session (`sessionId` null): its next run starts a
        new one, with the current MCP tool catalog. Needs `allow_session_reset=True`."""
        path = f"/api/agents/{quote(str(agent_id), safe='')}/runtime-state/reset-session"
        return await self._request("POST", path, json={})

    # -- tool profiles (`allow_tool_sync=True` for the two writes) -------------------------

    async def tool_connections(self) -> list[dict]:
        """The company's tool connections (`healthStatus`, `lastError` …)."""
        body = await self._get(self._company_path("tools/connections"))
        return [c for c in unwrap_list(body, "connections") if isinstance(c, dict)]

    async def effective_profiles(self, agent_id: str) -> list[dict]:
        """The tool profiles in force for one agent (`metadata.connectionId`, `entries`)."""
        body = await self._get(self._company_path(
            f"tools/profiles/effective/agents/{quote(str(agent_id), safe='')}"))
        return [p for p in unwrap_list(body, "profiles") if isinstance(p, dict)]

    async def refresh_catalog(self, connection_id: str) -> Any:
        """Reads the connection's tool list again (new tools become pending in its
        profiles). Needs `allow_tool_sync=True`."""
        path = f"/api/tool-connections/{quote(str(connection_id), safe='')}/catalog/refresh"
        return await self._request("POST", path, json={})

    async def connection_catalog(self, connection_id: str) -> list[dict]:
        """The connection's catalog entries (`id`, `toolName`)."""
        body = await self._get(
            f"/api/tool-connections/{quote(str(connection_id), safe='')}/catalog")
        return [e for e in unwrap_list(body, "entries", "tools", "catalog")
                if isinstance(e, dict)]

    async def profile_new_tools(self, profile_id: str) -> list[dict]:
        """The catalog entries not yet reviewed in a profile (`catalogEntryId`,
        `toolName`)."""
        body = await self._get(
            f"/api/tool-profiles/{quote(str(profile_id), safe='')}/new-tools")
        return [t for t in unwrap_list(body, "tools") if isinstance(t, dict)]

    async def review_new_tools(self, profile_id: str, decisions: list[dict]) -> Any:
        """`decisions`: `[{catalogEntryId, decision: "allow" | "keep_blocked"}]`. Needs
        `allow_tool_sync=True`."""
        path = f"/api/tool-profiles/{quote(str(profile_id), safe='')}/new-tools/review"
        return await self._request("POST", path, json={"decisions": decisions})

    async def include_tool(self, profile_id: str, connection_id: str, catalog_entry_id: str,
                           application_id: str | None = None) -> Any:
        """Adds an include entry for one catalog entry to a profile (a role tool that is in
        the catalog but neither included nor pending, e.g. removed from the profile earlier).
        Needs `allow_tool_sync=True`."""
        path = f"/api/tool-profiles/{quote(str(profile_id), safe='')}/entries"
        body = {"selectorType": "catalog_entry", "effect": "include",
                "connectionId": connection_id, "catalogEntryId": catalog_entry_id}
        if application_id:
            body["applicationId"] = application_id
        return await self._request("POST", path, json=body)

    async def board_api_keys(self) -> list[dict]:
        body = await self._get("/api/board-api-keys")
        return [k for k in unwrap_list(body) if isinstance(k, dict)]
