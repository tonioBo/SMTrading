"""The agents' Paperclip tool profiles kept in step with SMTrading's MCP catalog.

Paperclip keeps, per agent, a catalog of the tools of its SMTrading connection and a tool
profile (default: deny) that lists the catalog entries the agent may use. The catalog is
read again only on request, so a tool SMTrading adds stays invisible to the agents until
someone refreshes it (on 03/12 the catalogs were still the ones of 20/11).

1. `sync_tools` (run by `paperclip.sessions` when the catalog fingerprint changes, before
   the agents' sessions are reset), per agent with a role (`mcp.roles.role_of`; an agent
   with another name is left alone):
   - `POST /api/tool-connections/{connectionId}/catalog/refresh` for the connection of its
     tool profile (`GET …/tools/profiles/effective/agents/{agentId}`, the profile with
     `metadata.connectionId`), once per connection and pass;
   - `GET /api/tool-profiles/{profileId}/new-tools`, then one
     `POST …/new-tools/review`: `allow` for the tools of the role (`ROLE_TOOLS`),
     `keep_blocked` for the others;
   - the profile read again: every tool of the role must be an `include` entry, the ones
     that are not are reported (log, sessions state, one Telegram warning at the end).
   Idempotent (only the pending new tools are reviewed); a failure for one agent never
   stops the others and never raises.

2. `ConnectionHealth` (reader pass, every 5 minutes): `GET …/tools/connections`; a
   connection whose `healthStatus` is `error` gets one catalog refresh (that cleared it on
   03/12) and one Telegram warning per episode; while it stays in error it is flagged in
   «Salute del sistema» (`app_settings["paperclip_connections"]`). Paperclip's `lastError`
   text is shown only in the portal, never on Telegram.

Every request is made with no transaction open (R9)."""

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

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


async def _sync_agent(client: PaperclipClient, agent: dict, role: str, refreshed: set[str],
                      catalogs: dict[str, dict[str, str]]) -> AgentSync:
    aid = str(agent["id"])
    out = AgentSync(aid, str(agent.get("name") or aid), role)
    want = ROLE_TOOLS[role]
    profile = smtrading_profile(await client.effective_profiles(aid))
    if profile is None:
        out.error = "nessun profilo strumenti collegato"
        out.missing = sorted(want)
        return out
    pid, conn = str(profile["id"]), str(_metadata(profile)["connectionId"])
    if conn not in refreshed:
        await client.refresh_catalog(conn)
        refreshed.add(conn)
    decisions, out.allowed = decisions_for(await client.profile_new_tools(pid), want)
    out.blocked = len(decisions) - len(out.allowed)
    if decisions:
        await client.review_new_tools(pid, decisions)
    after = next((p for p in await client.effective_profiles(aid)
                  if str(p.get("id")) == pid), profile)
    if conn not in catalogs and any(not _entry_name(e) for e in _includes(after)):
        catalogs[conn] = {i: n for e in await client.connection_catalog(conn)
                          if (i := _entry_id(e)) and (n := _entry_name(e))}
    out.missing = sorted(want - included_names(after, catalogs.get(conn, {})))
    return out


async def sync_tools(client: PaperclipClient, agents: list[dict],
                     skip: Callable[[str], bool] = lambda _aid: False) -> list[AgentSync]:
    """Every agent with a role (and not `skip`ped): its profile aligned with its role.
    Never raises: an agent's failure is its `error`."""
    refreshed: set[str] = set()
    catalogs: dict[str, dict[str, str]] = {}
    results = []
    for agent in agents:
        aid = str(agent.get("id") or "")
        role = role_of(agent.get("name"))
        if not aid or role is None or skip(aid):
            continue
        try:
            r = await _sync_agent(client, agent, role, refreshed, catalogs)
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

DEFAULT_HEALTH: dict[str, Any] = {
    "errors": {},  # connection id -> {name, error, since, refreshed}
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
        return f"{head}: catalogo riletto, errore risolto."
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


class ConnectionHealth:
    def __init__(self, sessionmaker: async_sessionmaker, *,
                 client_factory: ClientFactory, clock: Callable[[], datetime]) -> None:
        self._sm = sessionmaker
        self._client_factory = client_factory
        self._clock = clock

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
        new: dict[str, dict] = {}  # connection id -> {cleared, refresh_failed, name}
        try:
            async with self._client_factory(cfg) as client:
                broken = {str(c["id"]): c for c in await client.tool_connections()
                          if c.get("id") and _is_error(c)}
                for cid, conn in broken.items():
                    if cid in known:
                        continue
                    failed = False
                    try:
                        await client.refresh_catalog(cid)
                    except PaperclipError as e:
                        failed = True
                        log.warning("catalog refresh of a connection in error failed: %s",
                                    e.message)
                    new[cid] = {"name": _conn_name(conn), "refresh_failed": failed}
                if new:
                    broken = {str(c["id"]): c for c in await client.tool_connections()
                              if c.get("id") and _is_error(c)}
        except PaperclipError as e:
            async with self._sm() as session, session.begin():
                state = await load_health(session, for_update=True)
                state.update(last_error=e.message, checked_at=self._clock().isoformat())
                await _save_health(session, state)
            return
        now = self._clock().isoformat()
        async with self._sm() as session, session.begin():
            state = await load_health(session, for_update=True)
            errors = {}
            for cid, conn in broken.items():
                prev = state["errors"].get(cid) or {}
                errors[cid] = {"name": _conn_name(conn), "error": _short(conn.get("lastError")),
                               "since": prev.get("since") or now, "refreshed": True}
            for cid, info in new.items():
                cleared = cid not in broken
                if cleared:
                    log.info("connection %s: error cleared by a catalog refresh", info["name"])
                else:
                    log.warning("connection %s in error after a catalog refresh", info["name"])
                await enqueue(session, source="system:sorv", category="system",
                              level="warning",
                              text=health_warning(info["name"], cleared,
                                                  info["refresh_failed"]))
            state.update(errors=errors, checked_at=now, last_error=None)
            await _save_health(session, state)
