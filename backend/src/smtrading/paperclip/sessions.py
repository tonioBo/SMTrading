"""Agents' Paperclip sessions refreshed after an MCP tool catalog change.

A Paperclip agent keeps its session (and the tool list it was given) between runs, so a
new or changed SMTrading tool reaches it only with a new session. At every reader pass
(the first one at worker start) the catalog fingerprint is compared with the stored one
(`app_settings["paperclip_sessions"]`):

- no stored fingerprint (new install): it is stored, nothing is reset;
- same fingerprint: nothing to do;
- another fingerprint, Paperclip configured and enabled: first every agent with a role
  gets its Paperclip tool profile aligned with the role (`paperclip.tool_sync`: catalog
  refresh of its SMTrading connection, new tools allowed / kept blocked, role tools still
  not included reported; once per agent and change, a failed sync retried at most
  `MAX_ATTEMPTS` times while the change is pending); then every agent of the company that
  is not running gets `POST /api/agents/{id}/runtime-state/reset-session`; a running one
  (or one whose status is not known) waits for the next pass. Once every agent is done
  the fingerprint is stored and one Telegram info message is sent (plus one warning
  when some role tools are still not enabled in Paperclip). The running check is
  best effort: the status is read from the agents list just before the resets, so an
  agent that starts a run in between can still be reset mid-run (Paperclip offers no
  conditional reset); its next run starts a new session anyway.

With no change pending, once an hour (`VERIFY_EVERY`) every agent's SMTrading profiles are
checked against its role (`_verify`): an agent lacking a role tool is synced the same way
and gets a new session; what still lacks is shown on «Salute del sistema» and warned once.

The agents already reset for the pending fingerprint are kept, so a later pass never
resets them again; a reset that fails is retried on the next passes, at most
`MAX_ATTEMPTS` times per agent (an error answer that did reset the session must not reset
it every 5 minutes). Failures are logged and shown in the Paperclip status; they never
reach the reader's error count. Every request is made outside any transaction (R9)."""

import asyncio
import copy
import json
import logging
import os
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.paperclip.client import PaperclipClient, PaperclipError
from smtrading.paperclip.config import PaperclipConfig
from smtrading.paperclip.tool_sync import sync_tools, sync_warning
from smtrading.risk.models import AppSetting
from smtrading.telegram.outbox import enqueue

log = logging.getLogger(__name__)

SESSIONS_KEY = "paperclip_sessions"
MAX_ATTEMPTS = 3
RUNNING = "running"
VERIFY_EVERY = timedelta(hours=1)

DEFAULT_SESSIONS: dict[str, Any] = {
    "fingerprint": None,  # the catalog the agents' sessions were refreshed for
    "pending": None,  # a newer catalog whose refresh is not finished
    "done": [],  # Paperclip agent ids already reset for `pending`
    "attempts": {},  # agent id -> failed resets for `pending`
    "given_up": [],  # agent names whose reset failed MAX_ATTEMPTS times
    "waiting": [],  # agent names left for the next pass (running, or the reset failed)
    "synced": [],  # Paperclip agent ids whose tool profile was synced for `pending`
    "sync_attempts": {},  # agent id -> failed tool profile syncs for `pending`
    "tools_missing": {},  # agent name -> role tools not enabled in Paperclip (last sync)
    "sync_errors": {},  # agent name -> why its tool profile was not synced (last sync)
    "last_error": None,
    "updated_at": None,
    "verified_at": None,  # last hourly check of the agents' profiles (no change pending)
    "verify_alerted": None,  # what the last check's warning said (sent once)
}

SessionClientFactory = Callable[[PaperclipConfig], PaperclipClient]


def done_text(count: int, given_up: list[str]) -> str:
    agents = "1 agente" if count == 1 else f"{count} agenti"
    text = f"Strumenti degli agenti aggiornati: sessioni ripartite per {agents}"
    if given_up:
        text += f" (non riuscito per: {', '.join(given_up)})"
    return text


async def load_sessions(session: AsyncSession, *, for_update: bool = False
                        ) -> dict[str, Any] | None:
    """The stored state, None when there is none yet (a new install)."""
    q = select(AppSetting.value).where(AppSetting.key == SESSIONS_KEY)
    raw = await session.scalar(q.with_for_update() if for_update else q)
    if not isinstance(raw, dict):
        return None
    state = copy.deepcopy(DEFAULT_SESSIONS)
    state.update({k: v for k, v in raw.items() if k in DEFAULT_SESSIONS})
    return state


async def save_sessions(session: AsyncSession, state: dict[str, Any]) -> None:
    value = {k: state.get(k, v) for k, v in DEFAULT_SESSIONS.items()}
    stmt = insert(AppSetting).values(key=SESSIONS_KEY, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))
    await session.flush()


def sessions_dto(state: dict[str, Any] | None) -> dict[str, Any]:
    """The «Paperclip» status block (no key, no URL)."""
    state = state or DEFAULT_SESSIONS
    return {
        "pending": state["pending"] is not None,
        "refreshed": len(state["done"] or []),
        "waiting": list(state["waiting"] or []),
        "given_up": list(state["given_up"] or []),
        "tools_missing": dict(state["tools_missing"] or {}),
        "sync_errors": dict(state["sync_errors"] or {}),
        "last_error": state["last_error"],
        "updated_at": state["updated_at"],
    }


def realigned_text(aligned: dict[str, list[str]], renewed: list[str]) -> str:
    """The hourly check found role tools not enabled in Paperclip and enabled them."""
    lines = ["⚠ Strumenti degli agenti riallineati in Paperclip (mancavano nel profilo)"]
    lines += [f"• {name}: {', '.join(tools)}" for name, tools in sorted(aligned.items())]
    if renewed:
        lines.append(f"Sessione ripartita per: {', '.join(sorted(renewed))}.")
    return "\n".join(lines)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _name(agent: dict) -> str:
    return str(agent.get("name") or agent.get("id"))


# SMTrading's own API, as Paperclip reaches it: the tool sync refreshes the agents' catalogs
# from it, so it must answer first (03/12: a sync right after a deploy met 502s and Paperclip
# put every agent's connection in «error»)
API_HEALTH_URL = os.environ.get("SMT_INTERNAL_API_HEALTH_URL", "http://api:8000/health")


async def api_ready(url: str = API_HEALTH_URL) -> bool:
    """True when SMTrading's API answers 200 twice, 3 s apart."""
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            for i in range(2):
                if i:
                    await asyncio.sleep(3)
                if (await http.get(url)).status_code != 200:
                    return False
        return True
    except Exception:  # noqa: BLE001 - not ready
        return False


class SessionRefresher:
    def __init__(self, sessionmaker: async_sessionmaker, *,
                 client_factory: SessionClientFactory | None = None,
                 clock: Callable[[], datetime],
                 ready: Callable[[], Awaitable[bool]] = api_ready) -> None:
        self._ready = ready
        self._sm = sessionmaker
        self._client_factory = client_factory or (
            lambda cfg: PaperclipClient(cfg, allow_session_reset=True, allow_tool_sync=True))
        self._clock = clock

    async def refresh(self, cfg: PaperclipConfig, fingerprint: str) -> None:
        async with self._sm() as session, session.begin():
            state = await load_sessions(session, for_update=True)
            if state is None or state["fingerprint"] is None:
                state = copy.deepcopy(DEFAULT_SESSIONS)
                state.update(fingerprint=fingerprint, updated_at=self._clock().isoformat())
                await save_sessions(session, state)
                log.info("mcp tool catalog fingerprint stored (first run)")
                return
            unchanged = state["fingerprint"] == fingerprint
            if unchanged:
                if state["pending"] is not None:  # the catalog went back: nothing to do
                    state.update({k: copy.deepcopy(DEFAULT_SESSIONS[k]) for k in
                                  ("pending", "done", "attempts", "given_up", "waiting",
                                   "synced", "sync_attempts", "last_error")})
                    await save_sessions(session, state)
                    return
                if not self._verify_due(state):
                    return
        if not cfg.enabled or not cfg.complete or cfg.unreadable:
            return  # the change stays pending until Paperclip is configured
        if not await self._ready():
            log.info("mcp tool catalog changed or check due: SMTrading's API not ready yet, "
                     "postponed")
            return  # the change stays pending: the next pass tries again
        if unchanged:
            await self._verify(cfg)
            return
        if state["pending"] != fingerprint:  # a new change: start over
            state.update(pending=fingerprint, done=[], attempts={}, given_up=[], synced=[],
                         sync_attempts={}, tools_missing={}, sync_errors={})
        await self._reset(cfg, state)

    def _verify_due(self, state: dict[str, Any]) -> bool:
        """The hourly check is due: VERIFY_EVERY since the last check (or, before the
        first one, since the state was last written)."""
        last = _parse(state.get("verified_at")) or _parse(state.get("updated_at"))
        return last is None or self._clock() - last >= VERIFY_EVERY

    async def _verify(self, cfg: PaperclipConfig) -> None:
        """The hourly check with no catalog change pending (04/12: the News Analyst lacked
        five role tools for a day and nothing said so): every agent's SMTrading profiles
        read; one that lacks a role tool gets the same sync as after a change (catalog
        refresh, role tools allowed) and, when that added tools and it is not running, a
        new session. Still missing afterwards: in the state («Salute del sistema») and one
        Telegram warning while the list stays the same. Never raises."""
        now = self._clock().isoformat()
        try:
            async with self._client_factory(cfg) as client:
                agents = await client.agents()
                results = await sync_tools(client, agents, check_first=True)
                status = {str(a.get("id")): a.get("status") for a in agents}
                renewed = []
                for r in results:
                    if not r.allowed or status.get(r.agent_id) in (None, RUNNING):
                        continue
                    try:
                        await client.reset_session(r.agent_id)
                        renewed.append(r.name)
                    except PaperclipError as e:
                        log.warning("session reset after a tool realignment failed: %s",
                                    e.message)
        except PaperclipError as e:
            log.warning("paperclip tool profile check failed: %s", e.message)
            async with self._sm() as session, session.begin():
                current = await load_sessions(session, for_update=True) or copy.deepcopy(
                    DEFAULT_SESSIONS)
                current.update(verified_at=now,
                               last_error=f"controllo strumenti agenti non riuscito: {e.message}")
                await save_sessions(session, current)
            return
        missing = {r.name: r.missing for r in results if r.missing}
        errors = {r.name: r.error for r in results if r.error}
        aligned = {r.name: r.allowed for r in results if r.allowed}
        signature = json.dumps([missing, errors], sort_keys=True) if missing or errors else None
        async with self._sm() as session, session.begin():
            current = await load_sessions(session, for_update=True) or copy.deepcopy(
                DEFAULT_SESSIONS)
            if aligned:
                log.warning("tool profiles realigned by the hourly check: %s", aligned)
                await enqueue(session, source="system:sorv", category="system", level="warning",
                              text=realigned_text(aligned, renewed))
            if signature and signature != current["verify_alerted"]:
                await enqueue(session, source="system:sorv", category="system", level="warning",
                              text=sync_warning(missing, errors))
            current.update(tools_missing=missing, sync_errors=errors, verified_at=now,
                           verify_alerted=signature, last_error=None)
            await save_sessions(session, current)

    async def _reset(self, cfg: PaperclipConfig, state: dict[str, Any]) -> None:
        done: list[str] = list(state["done"])
        attempts: dict[str, int] = dict(state["attempts"])
        given_up: list[str] = list(state["given_up"])
        waiting: list[str] = []
        errors: list[str] = []
        sync: dict[str, Any] = {k: copy.deepcopy(state[k]) for k in
                                ("synced", "sync_attempts", "tools_missing", "sync_errors")}
        try:
            async with self._client_factory(cfg) as client:
                agents = await client.agents()
                await self._sync_profiles(client, agents, sync)
                for agent in agents:
                    aid = str(agent.get("id") or "")
                    if not aid or aid in done or attempts.get(aid, 0) >= MAX_ATTEMPTS:
                        continue
                    if not agent.get("status") or agent.get("status") == RUNNING:
                        waiting.append(_name(agent))
                        continue
                    try:
                        await client.reset_session(aid)
                    except PaperclipError as e:
                        attempts[aid] = attempts.get(aid, 0) + 1
                        errors.append(f"{_name(agent)}: {e.message}")
                        if attempts[aid] >= MAX_ATTEMPTS:
                            given_up.append(_name(agent))
                        else:
                            waiting.append(_name(agent))
                        continue
                    done.append(aid)
        except PaperclipError as e:
            # the agents could not be listed: nothing was reset in this pass
            log.warning("paperclip session refresh failed: %s", e.message)
            await self._save(state, done=done, attempts=attempts, given_up=given_up,
                             waiting=list(state["waiting"]), sync=sync,
                             last_error=f"sessioni agenti non aggiornate: {e.message}")
            return
        except Exception:
            # keep the resets already made: they must not be made again on the next pass
            await self._save(state, done=done, attempts=attempts, given_up=given_up,
                             waiting=list(state["waiting"]), sync=sync,
                             last_error="sessioni agenti non aggiornate: errore interno")
            raise
        last_error = ("sessione non azzerata per " + "; ".join(errors)) if errors else None
        if errors:
            log.warning("paperclip session reset failed for %s agent(s)", len(errors))
        finished = not waiting
        await self._save(state, done=done, attempts=attempts, given_up=given_up,
                         waiting=waiting, sync=sync, last_error=last_error,
                         finished=finished)

    @staticmethod
    async def _sync_profiles(client: PaperclipClient, agents: list[dict],
                             sync: dict[str, Any]) -> None:
        """The agents' tool profiles aligned with their roles, before any reset; `sync`
        (the state's sync fields) updated in place. Never raises."""
        synced, attempts = sync["synced"], sync["sync_attempts"]
        missing, errors = sync["tools_missing"], sync["sync_errors"]

        def skip(aid: str) -> bool:
            return aid in synced or attempts.get(aid, 0) >= MAX_ATTEMPTS

        for r in await sync_tools(client, agents, skip):
            if r.error:
                attempts[r.agent_id] = attempts.get(r.agent_id, 0) + 1
                errors[r.name] = r.error
            else:
                synced.append(r.agent_id)
                errors.pop(r.name, None)
            if r.missing:
                missing[r.name] = r.missing
            else:
                missing.pop(r.name, None)

    async def _save(self, state: dict[str, Any], *, done: list[str],
                    attempts: dict[str, int], given_up: list[str], waiting: list[str],
                    sync: dict[str, Any], last_error: str | None,
                    finished: bool = False) -> None:
        pending = state["pending"]
        async with self._sm() as session, session.begin():
            current = await load_sessions(session, for_update=True) or copy.deepcopy(
                DEFAULT_SESSIONS)
            current.update(done=done, attempts=attempts, given_up=given_up, waiting=waiting,
                           last_error=last_error, pending=pending,
                           updated_at=self._clock().isoformat(), **sync)
            if finished:
                current.update(fingerprint=pending, pending=None, done=[], attempts={},
                               waiting=[], synced=[], sync_attempts={})
                warning = sync_warning(sync["tools_missing"], sync["sync_errors"])
                if warning:
                    await enqueue(session, source="system:sorv", category="system",
                                  level="warning", text=warning)
                if done or given_up:
                    await enqueue(session, source="system:sorv", category="system",
                                  level="info", text=done_text(len(done), given_up))
                log.info("mcp tool catalog changed: %s agent session(s) refreshed",
                         len(done))
            await save_sessions(session, current)
