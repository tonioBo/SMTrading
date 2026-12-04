"""The agents' Paperclip tool profiles kept in step with SMTrading's MCP catalog.

Paperclip keeps, per agent, a catalog of the tools of its SMTrading connection and a tool
profile (default: deny) that lists the catalog entries the agent may use. The catalog is
read again only on request, so a tool SMTrading adds stays invisible to the agents until
someone refreshes it (on 03/12 the catalogs were still the ones of 20/11).

1. `sync_tools` (run by `paperclip.sessions` when the catalog fingerprint changes, before
   the agents' sessions are reset, and by its hourly check when an agent lacks a role
   tool), per agent with a role (`mcp.roles.role_of`; an agent with another name is left
   alone):
   - the agent's SMTrading profiles (`GET …/tools/profiles/effective/agents/{agentId}`):
     every profile bound (`metadata.connectionId`) to a connection whose URL is SMTrading's
     MCP endpoint as Paperclip reaches it (`MCP_URL`), minus the connections an enabled
     «block» policy closes to that agent (`GET …/tools/policies`, the agents' isolation).
     On 04/12 the News Analyst had two such profiles, one on a connection blocked to it:
     the sync aligned that one and reported nothing missing, while the profile in use
     lacked five role tools. Connections or policies not readable (or no URL match): the
     former choice, one profile, the SMTrading-named one or the first;
   - `POST /api/tool-connections/{connectionId}/catalog/refresh` for the connection of
     each of those profiles, once per connection and pass;
   - `GET /api/tool-profiles/{profileId}/new-tools`, then one
     `POST …/new-tools/review`: `allow` for the tools of the role (`ROLE_TOOLS`),
     `keep_blocked` for the others;
   - the profiles read again: every tool of the role must be an `include` entry of one of
     them, the ones that are not are reported (log, sessions state, one Telegram warning
     at the end).
   With `check_first` (the hourly check) an agent whose profiles already include every
   role tool gets no write at all.
   Idempotent (only the pending new tools are reviewed); a failure for one agent never
   stops the others and never raises.

2. `ConnectionHealth` (reader pass, every 5 minutes): `GET …/tools/connections`; a
   connection whose `healthStatus` is `error` gets a catalog refresh (that cleared it on
   03/12), again every `RETRY_EVERY_S` while the error lasts. Nothing is touched nor said
   while SMTrading's own API is not answering (`ready`): a deploy restarts it and Paperclip
   marks every connection in error for that minute (04/12: 9 warnings and a critical
   sentinel alert for a restart). A refresh that clears the error at once says nothing; an
   error still there after its refresh gets one Telegram warning per episode, and its end
   one «risolto» line. While in error a connection is flagged in «Salute del sistema»
   (`app_settings["paperclip_connections"]`). Paperclip's `lastError` text is shown only in
   the portal, never on Telegram.

Every request is made with no transaction open (R9)."""

import copy
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.mcp.roles import ROLE_TOOLS, role_of
from smtrading.paperclip.client import PaperclipClient, PaperclipError
from smtrading.paperclip.config import PaperclipConfig
from smtrading.risk.models import AppSetting
from smtrading.telegram.outbox import enqueue

log = logging.getLogger(__name__)

ALLOW, KEEP_BLOCKED, INCLUDE = "allow", "keep_blocked", "include"
HEALTH_KEY = "paperclip_connections"
ERROR_STATUS = "error"
MAX_TOOLS_LISTED = 12
LAST_ERROR_MAX = 200
BLOCK = "block"
# SMTrading's MCP endpoint as Paperclip reaches it (the URL of the agents' connections)
MCP_URL = os.environ.get("SMT_PAPERCLIP_MCP_URL", "http://api:8000/mcp")


# -- 1. profiles --------------------------------------------------------------------------

@dataclass
class AgentSync:
    agent_id: str
    name: str
    role: str
    allowed: list[str] = field(default_factory=list)  # allowed in this pass
    blocked: int = 0  # kept blocked in this pass
    missing: list[str] = field(default_factory=list)  # role tools not included
    error: str | None = None


def _metadata(profile: dict) -> dict:
    meta = profile.get("metadata")
    return meta if isinstance(meta, dict) else {}


def smtrading_profile(profiles: list[dict]) -> dict | None:
    """The agent's profile bound to a connection; with several, the SMTrading one."""
    bound = [p for p in profiles if _metadata(p).get("connectionId") and p.get("id")]
    for p in bound:
        label = " ".join(str(v) for v in (p.get("name"), p.get("key"),
                                         _metadata(p).get("connectionName")) if v)
        if "smtrading" in label.lower():
            return p
    return bound[0] if bound else None


def _norm_url(url: Any) -> str | None:
    """scheme://host:port/path (lower-case scheme and host, explicit port, no trailing
    slash); None for anything that is not an http(s) URL."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        u = urlsplit(url.strip())
        scheme = u.scheme.lower()
        port = u.port or {"http": 80, "https": 443}.get(scheme)
    except ValueError:
        return None
    if scheme not in ("http", "https") or not u.hostname:
        return None
    return f"{scheme}://{u.hostname.lower()}:{port}{u.path.rstrip('/')}"


def connection_url(conn: dict) -> str | None:
    for holder in (conn.get("transportConfig"), conn.get("config")):
        if isinstance(holder, dict) and holder.get("url"):
            return str(holder["url"])
    return None


def smtrading_connections(connections: list[dict], mcp_url: str = MCP_URL) -> set[str]:
    """The ids of the connections to SMTrading's MCP endpoint (archived or disabled ones
    left out)."""
    want = _norm_url(mcp_url)
    return {str(c["id"]) for c in connections
            if c.get("id") and want and _norm_url(connection_url(c)) == want
            and c.get("enabled", True) is not False
            and str(c.get("status") or "active").lower() != "archived"}


def blocked_connections(policies: list[dict], agent_id: str) -> set[str]:
    """The connections an enabled «block» policy closes to this agent."""
    out: set[str] = set()
    for p in policies:
        sel = p.get("selectors")
        if (not isinstance(sel, dict) or p.get("enabled") is False
                or str(p.get("policyType") or "").lower() != BLOCK
                or str(sel.get("agentId") or "") != agent_id):
            continue
        out.update(str(c) for c in sel.get("connectionIds") or [] if c)
    return out


def smtrading_profiles(profiles: list[dict], smt_conns: set[str] | None,
                       blocked: set[str]) -> list[dict]:
    """The agent's profiles to keep aligned: bound to an SMTrading connection that is not
    blocked to it; with no SMTrading connection known, the former single choice."""
    bound = [p for p in profiles if _metadata(p).get("connectionId") and p.get("id")
             and str(_metadata(p)["connectionId"]) not in blocked]
    if smt_conns:
        return [p for p in bound if str(_metadata(p)["connectionId"]) in smt_conns]
    one = smtrading_profile(bound)
    return [one] if one else []


def _entry_id(entry: dict) -> str | None:
    v = entry.get("catalogEntryId") or entry.get("id")
    return str(v) if v else None


def _entry_name(entry: dict) -> str | None:
    v = entry.get("toolName") or entry.get("name")
    return str(v) if v else None


def _includes(profile: dict) -> list[dict]:
    return [e for e in profile.get("entries") or []
            if isinstance(e, dict) and e.get("effect") == INCLUDE]


def included_names(profile: dict, catalog: dict[str, str]) -> set[str]:
    """The tool names of the profile's `include` entries (by the catalog when an entry
    carries only its id)."""
    out = set()
    for e in _includes(profile):
        name = _entry_name(e) or catalog.get(_entry_id(e) or "")
        if name:
            out.add(name)
    return out


def decisions_for(pending: list[dict], want: frozenset[str]) -> tuple[list[dict], list[str]]:
    """The review of the pending new tools, and the names allowed."""
    decisions, allowed = [], []
    for t in pending:
        eid, name = _entry_id(t), _entry_name(t)
        if not eid:
            continue
        ok = name in want
        decisions.append({"catalogEntryId": eid, "decision": ALLOW if ok else KEEP_BLOCKED})
        if ok:
            allowed.append(str(name))
    return decisions, sorted(allowed)


@dataclass
class _Pass:
    """Read once per sync pass: SMTrading's connections (None: unknown, the former single
    profile choice) and the policies; the connections already refreshed and the catalogs
    read (connection id -> entry id -> tool name)."""
    smt_conns: set[str] | None = None
    policies: list[dict] = field(default_factory=list)
    refreshed: set[str] = field(default_factory=set)
    catalogs: dict[str, dict[str, str]] = field(default_factory=dict)


async def _included(client: PaperclipClient, profiles: list[dict], ps: _Pass) -> set[str]:
    """The tool names included by any of the profiles."""
    out: set[str] = set()
    for p in profiles:
        conn = str(_metadata(p)["connectionId"])
        if conn not in ps.catalogs and any(not _entry_name(e) for e in _includes(p)):
            ps.catalogs[conn] = {i: n for e in await client.connection_catalog(conn)
                                 if (i := _entry_id(e)) and (n := _entry_name(e))}
        out |= included_names(p, ps.catalogs.get(conn, {}))
    return out


async def _sync_agent(client: PaperclipClient, agent: dict, role: str, ps: _Pass,
                      check_first: bool = False) -> AgentSync:
    aid = str(agent["id"])
    out = AgentSync(aid, str(agent.get("name") or aid), role)
    want = ROLE_TOOLS[role]
    profiles = smtrading_profiles(await client.effective_profiles(aid), ps.smt_conns,
                                  blocked_connections(ps.policies, aid))
    if not profiles:
        out.error = "nessun profilo strumenti collegato"
        out.missing = sorted(want)
        return out
    if check_first and not want - await _included(client, profiles, ps):
        return out  # every role tool already included: no write
    allowed: set[str] = set()
    for profile in profiles:
        pid, conn = str(profile["id"]), str(_metadata(profile)["connectionId"])
        if conn not in ps.refreshed:
            await client.refresh_catalog(conn)
            ps.refreshed.add(conn)
            ps.catalogs.pop(conn, None)  # read again: the refresh may add entries
        decisions, names = decisions_for(await client.profile_new_tools(pid), want)
        allowed.update(names)
        out.blocked += len(decisions) - len(names)
        if decisions:
            await client.review_new_tools(pid, decisions)
    ids = {str(p["id"]) for p in profiles}
    after = [p for p in await client.effective_profiles(aid) if str(p.get("id")) in ids]
    missing = want - await _included(client, after or profiles, ps)
    if missing:
        # a role tool in the catalog but neither included nor pending (04/12: removed from
        # the profile earlier, the review of new tools never saw it again): include it
        first = (after or profiles)[0]
        pid, conn = str(first["id"]), str(_metadata(first)["connectionId"])
        for e in await client.connection_catalog(conn):
            name, eid = _entry_name(e), _entry_id(e)
            if name in missing and eid:
                await client.include_tool(pid, conn, eid, e.get("applicationId"))
                allowed.add(name)
        after = [p for p in await client.effective_profiles(aid) if str(p.get("id")) in ids]
        missing = want - await _included(client, after or profiles, ps)
    out.allowed = sorted(allowed)
    out.missing = sorted(missing)
    return out


async def _read_pass(client: PaperclipClient) -> _Pass:
    ps = _Pass()
    try:
        ps.smt_conns = smtrading_connections(await client.tool_connections()) or None
        ps.policies = await client.tool_policies()
    except PaperclipError as e:
        log.warning("tool connections or policies not readable (%s): one profile per agent",
                    e.message)
        ps.smt_conns, ps.policies = None, []
    return ps


async def sync_tools(client: PaperclipClient, agents: list[dict],
                     skip: Callable[[str], bool] = lambda _aid: False, *,
                     check_first: bool = False) -> list[AgentSync]:
    """Every agent with a role (and not `skip`ped): its SMTrading profiles aligned with
    its role. Never raises: an agent's failure is its `error`."""
    ps = await _read_pass(client)
    results = []
    for agent in agents:
        aid = str(agent.get("id") or "")
        role = role_of(agent.get("name"))
        if not aid or role is None or skip(aid):
            continue
        try:
            r = await _sync_agent(client, agent, role, ps, check_first)
        except PaperclipError as e:
            r = AgentSync(aid, str(agent.get("name") or aid), role, error=e.message)
        except Exception:
            log.warning("tool profile sync failed for an agent", exc_info=True)
            r = AgentSync(aid, str(agent.get("name") or aid), role, error="errore interno")
        if r.allowed or r.blocked:
            log.info("tool profile of %s: %s allowed, %s kept blocked", r.name,
                     len(r.allowed), r.blocked)
        if r.missing:
            log.warning("tool profile of %s: %s role tool(s) not included: %s", r.name,
                        len(r.missing), ", ".join(r.missing))
        if r.error:
            log.warning("tool profile of %s not synced: %s", r.name, r.error)
        results.append(r)
    return results


def _tools_text(tools: list[str]) -> str:
    shown = ", ".join(tools[:MAX_TOOLS_LISTED])
    more = len(tools) - MAX_TOOLS_LISTED
    return shown + (f" e altri {more}" if more > 0 else "")


def sync_warning(missing: dict[str, list[str]], errors: dict[str, str]) -> str | None:
    """One impersonal Telegram warning for the tools the agents still cannot use."""
    if not missing and not errors:
        return None
    lines = ["⚠ Strumenti degli agenti non abilitati in Paperclip"]
    lines += [f"• {name}: {_tools_text(tools)}" for name, tools in sorted(missing.items())]
    lines += [f"• {name}: profilo non aggiornato ({err})"
              for name, err in sorted(errors.items())]
    lines.append("Da fare: abilitarli nel profilo strumenti dell'agente in Paperclip.")
    return "\n".join(lines)


# -- 2. connection health -----------------------------------------------------------------

RETRY_EVERY_S = 900  # a connection still in error gets a new catalog refresh this often

DEFAULT_HEALTH: dict[str, Any] = {
    "errors": {},  # connection id -> {name, error, since, refreshed_at, warned}
    "checked_at": None,
    "last_error": None,  # the check itself failed
}


def _is_error(conn: dict) -> bool:
    return str(conn.get("healthStatus") or "").strip().lower() == ERROR_STATUS


def _conn_name(conn: dict) -> str:
    return str(conn.get("name") or conn.get("displayName") or conn.get("id"))


def _short(text: Any) -> str | None:
    if not text:
        return None
    text = " ".join(str(text).split())
    return text if len(text) <= LAST_ERROR_MAX else text[:LAST_ERROR_MAX - 1] + "…"


def health_warning(name: str, cleared: bool, refresh_failed: bool) -> str:
    head = f"⚠ Collegamento strumenti «{name}» in errore in Paperclip"
    if cleared:
        return f"✅ Collegamento strumenti «{name}» di nuovo a posto in Paperclip."
    how = "rilettura del catalogo non riuscita" if refresh_failed else \
        "la rilettura del catalogo non l'ha risolto"
    return (f"{head}: {how}; gli agenti non vedono gli strumenti di questo collegamento. "
            f"Da fare: controllare il collegamento in Paperclip.")


async def load_health(session: AsyncSession, *, for_update: bool = False) -> dict[str, Any]:
    q = select(AppSetting.value).where(AppSetting.key == HEALTH_KEY)
    raw = await session.scalar(q.with_for_update() if for_update else q)
    state = copy.deepcopy(DEFAULT_HEALTH)
    if isinstance(raw, dict):
        state.update({k: v for k, v in raw.items() if k in DEFAULT_HEALTH})
    if not isinstance(state["errors"], dict):
        state["errors"] = {}
    return state


async def _save_health(session: AsyncSession, state: dict[str, Any]) -> None:
    value = {k: state.get(k, v) for k, v in DEFAULT_HEALTH.items()}
    stmt = insert(AppSetting).values(key=HEALTH_KEY, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


def health_reasons(state: dict[str, Any] | None) -> list[str]:
    """«Salute del sistema»: one reason per connection in error."""
    out = []
    for c in ((state or {}).get("errors") or {}).values():
        text = f"collegamento strumenti «{c.get('name')}» in errore in Paperclip"
        if c.get("error"):
            text += f": {c['error']}"
        out.append(text)
    return out


ClientFactory = Callable[[PaperclipConfig], PaperclipClient]


async def _ready_always() -> bool:
    return True


class ConnectionHealth:
    def __init__(self, sessionmaker: async_sessionmaker, *,
                 client_factory: ClientFactory, clock: Callable[[], datetime],
                 ready: Callable[[], Awaitable[bool]] = _ready_always) -> None:
        self._sm = sessionmaker
        self._client_factory = client_factory
        self._clock = clock
        self._ready = ready

    async def check(self, cfg: PaperclipConfig) -> None:
        """One pass; never raises."""
        if not cfg.enabled or not cfg.complete or cfg.unreadable:
            return
        try:
            await self._check(cfg)
        except Exception:
            log.warning("paperclip connection health check failed", exc_info=True)

    async def _check(self, cfg: PaperclipConfig) -> None:
        async with self._sm() as session:
            known = (await load_health(session))["errors"]
        now_dt = self._clock()
        refreshed: dict[str, bool] = {}  # connection id -> the refresh failed
        try:
            async with self._client_factory(cfg) as client:
                broken = {str(c["id"]): c for c in await client.tool_connections()
                          if c.get("id") and _is_error(c)}
                if broken and not await self._ready():
                    log.info("tool connections in error while SMTrading's API is not "
                             "answering (a restart?): checked again on the next pass")
                    return
                for cid in broken:
                    last = (known.get(cid) or {}).get("refreshed_at")
                    if last and (now_dt - datetime.fromisoformat(last)).total_seconds() \
                            < RETRY_EVERY_S:
                        continue
                    failed = False
                    try:
                        await client.refresh_catalog(cid)
                    except PaperclipError as e:
                        failed = True
                        log.warning("catalog refresh of a connection in error failed: %s",
                                    e.message)
                    refreshed[cid] = failed
                if refreshed:
                    broken = {str(c["id"]): c for c in await client.tool_connections()
                              if c.get("id") and _is_error(c)}
        except PaperclipError as e:
            async with self._sm() as session, session.begin():
                state = await load_health(session, for_update=True)
                state.update(last_error=e.message, checked_at=now_dt.isoformat())
                await _save_health(session, state)
            return
        now = now_dt.isoformat()
        async with self._sm() as session, session.begin():
            state = await load_health(session, for_update=True)
            errors = {}
            for cid, conn in broken.items():
                prev = state["errors"].get(cid) or {}
                name = _conn_name(conn)
                warned = bool(prev.get("warned"))
                if not warned:  # still in error after its refresh: said once per episode
                    log.warning("connection %s in error after a catalog refresh", name)
                    await enqueue(session, source="system:sorv", category="system",
                                  level="warning",
                                  text=health_warning(name, False, refreshed.get(cid, False)))
                    warned = True
                errors[cid] = {"name": name, "error": _short(conn.get("lastError")),
                               "since": prev.get("since") or now,
                               "refreshed_at": now if cid in refreshed
                               else prev.get("refreshed_at"),
                               "warned": warned}
            for cid, prev in state["errors"].items():
                if cid not in broken and prev.get("warned"):
                    await enqueue(session, source="system:sorv", category="system",
                                  level="info",
                                  text=health_warning(prev.get("name") or cid, True, False))
            for cid in refreshed:
                if cid not in broken:
                    log.info("connection %s: error cleared by a catalog refresh", cid)
            state.update(errors=errors, checked_at=now, last_error=None)
            await _save_health(session, state)
