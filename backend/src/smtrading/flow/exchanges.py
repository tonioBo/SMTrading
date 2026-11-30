"""«Fiume dei flussi»: the exchanges between agents in Paperclip (who → who, when, about
what), read only.

What counts as an exchange (an agent acting on an issue that concerns another agent):

    task     «compito»   an agent opens an issue assigned to another agent
    handoff  «passaggio» an agent reassigns an issue to another agent
    comment  «commento»  an agent comments on an issue assigned to another agent
    reply    «risposta»  the assignee comments on an issue another agent opened

Users, routines, the system, tool calls and an agent talking to itself are not
exchanges; nor are the agents without a node (Paperclip agent matched to an SMTrading
agent: `agent_map`, else the same name). A comment a few seconds after a task or a handoff
of the same agent to the same agent on the same issue is the same exchange (a reassignment
with its note). The recipient is the issue's assignee (or creator) at the read, not at the
time of the comment: an issue reassigned since then shows the newer one.

Only the short subject leaves Paperclip: the issue's identifier and title (one line, at
most SUBJECT_MAX characters). Comment bodies, snippets and issue descriptions are dropped
as soon as they are read: they never sit in the cache nor reach an answer; the full text
stays in Paperclip.

The read (GET only, `PaperclipClient`, the board key server side): the issues touched in
the last LOOKBACK (`issues?updatedSince=…&view=compact`) and the agents' audit, one call
per action (`audit/agent-actions?action=…&from=…`, at most AUDIT_PAGES_MAX pages); when the
audit is refused (403/404: a key without the audit permission) the company's activity
log (`activity?entityType=issue`, its latest ACTIVITY_LIMIT rows) instead. Cached
CACHE_TTL_S per configuration (one read per minute at most, whoever asks: the page, the map,
the summary); a failed or slow read is cached too and answers «scambi non disponibili».
No transaction is open during the request (R9).

    event  {id: "pc:<audit row id>", ts, kind "exchange", who "agent:<id>", path
           ["agent:<from>", "agent:<to>"], hops ["<act_it> <issue>: <subject>"], outcome
           "ok", latency_ms null, symbol null, act, act_it, issue (identifier), subject}

The pairs that talked are the map's agent ↔ agent links (`flow.map.agent_pair`)."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.flow.agents import _ts, matched_agents, off_reason, paperclip_snapshot
from smtrading.flow.cache import TtlCache
from smtrading.flow.map import agent_key, agent_pair
from smtrading.paperclip.client import PaperclipClient, PaperclipError
from smtrading.paperclip.config import PaperclipConfig, load_config, smt_agents

log = logging.getLogger(__name__)

LOOKBACK = timedelta(hours=26)  # a replay window (≤ 24 h) of the last day, «oggi»
CACHE_TTL_S = 60
PAPERCLIP_TIMEOUT_S = 5.0  # each request
FETCH_TIMEOUT_S = 10.0  # the whole read
ACTIONS = ("issue.created", "issue.comment_added", "issue.updated")
AUDIT_PAGE = 200  # Paperclip's maximum
AUDIT_PAGES_MAX = 5
ISSUES_LIMIT = 500
ACTIVITY_LIMIT = 500
SUBJECT_MAX = 60
SAME_EXCHANGE = timedelta(seconds=5)
UNAVAILABLE = "scambi non disponibili"
ACT_IT = {"task": "compito", "handoff": "passaggio", "comment": "commento",
          "reply": "risposta"}
_REFUSED = frozenset({"HTTP 403", "HTTP 404"})

_reads = TtlCache(CACHE_TTL_S)


# -- pure ---------------------------------------------------------------------------------

def short_subject(text: Any) -> str:
    """One line, at most SUBJECT_MAX characters (cut with «…»)."""
    line = " ".join(str(text or "").split())
    return line if len(line) <= SUBJECT_MAX else line[:SUBJECT_MAX - 1].rstrip() + "…"


def _id(value: Any) -> str | None:
    return str(value) if value else None


def issue_index(issues: list[dict]) -> dict[str, dict]:
    """Issue id -> {identifier, title, assignee, creator}: what an exchange needs, nothing
    else (no description)."""
    out = {}
    for i in issues:
        if isinstance(i, dict) and i.get("id"):
            out[str(i["id"])] = {"identifier": _id(i.get("identifier")),
                                 "title": short_subject(i.get("title")),
                                 "assignee": _id(i.get("assigneeAgentId")),
                                 "creator": _id(i.get("createdByAgentId"))}
    return out


def slim_row(row: dict) -> dict | None:
    """An audit or activity row with only what an exchange needs (no body, no snippet)."""
    if not isinstance(row, dict) or row.get("action") not in ACTIONS:
        return None
    details = row.get("details") if isinstance(row.get("details"), dict) else {}
    changes = details.get("changes") if isinstance(details.get("changes"), dict) else {}
    assignee = changes.get("assigneeAgentId")
    entity = row.get("entity") if isinstance(row.get("entity"), dict) else {}
    issue = entity.get("issue") if isinstance(entity.get("issue"), dict) else {}
    return {"id": _id(row.get("id")), "action": row["action"],
            "actor_type": row.get("actorType"),
            "actor": _id(row.get("agentId") or row.get("actorId")),
            "issue_id": _id(row.get("entityId") or issue.get("id")),
            "at": row.get("createdAt"),
            "identifier": _id(details.get("identifier") or issue.get("identifier")),
            "title": short_subject(details.get("title") or details.get("issueTitle")
                                   or issue.get("title")),
            "reassigned_to": _id(assignee.get("to")) if isinstance(assignee, dict) else None}


def _recipient(row: dict, issue: dict | None) -> tuple[str | None, str | None]:
    """(act, the Paperclip agent the row speaks to)."""
    actor = row["actor"]
    if row["action"] == "issue.updated":
        return "handoff", row["reassigned_to"]
    if issue is None:
        return None, None
    if row["action"] == "issue.created":
        return "task", issue["assignee"]
    if issue["assignee"] and issue["assignee"] != actor:
        return "comment", issue["assignee"]
    return "reply", issue["creator"]


def exchange_events(rows: list, issues: dict[str, dict], node_of: dict[str, str]
                    ) -> list[dict]:
    """The exchanges (module docstring) of audit/activity `rows`, given the issue index and
    the Paperclip agent id -> node key; oldest first, one per id."""
    found: list[dict] = []
    for raw in rows:
        row = raw if isinstance(raw, dict) and "actor_type" in raw else slim_row(raw)
        if row is None or row["actor_type"] != "agent" or not row["id"]:
            continue
        ts = _ts(row["at"])
        src = node_of.get(row["actor"] or "")
        if ts is None or src is None:
            continue
        issue = issues.get(row["issue_id"] or "")
        act, to = _recipient(row, issue)
        dst = node_of.get(to or "")
        if act is None or dst is None or dst == src:
            continue
        ident = (issue or {}).get("identifier") or row["identifier"] or ""
        subject = (issue or {}).get("title") or row["title"]
        act_it = ACT_IT[act]
        found.append({"id": f"pc:{row['id']}", "ts": ts, "kind": "exchange", "who": src,
                      "path": [src, dst], "hops": [f"{act_it} {ident}: {subject}".strip()],
                      "outcome": "ok", "latency_ms": None, "symbol": None, "act": act,
                      "act_it": act_it, "issue": ident or None, "subject": subject})
    found.sort(key=lambda e: (e["ts"], e["id"]))
    out: list[dict] = []
    seen: set[str] = set()
    for e in found:
        if e["id"] in seen:
            continue
        if e["act"] in ("comment", "reply") and any(
                p["act"] in ("task", "handoff") and p["path"] == e["path"]
                and p["issue"] == e["issue"] and e["ts"] - p["ts"] <= SAME_EXCHANGE
                for p in out[-5:]):
            continue
        seen.add(e["id"])
        out.append(e)
    return out


def exchange_links(events: list[dict]) -> list[list[str]]:
    """The agent ↔ agent pairs of `events`, once each, in the map's direction, sorted."""
    return [list(p) for p in sorted({tuple(agent_pair(*e["path"])) for e in events})]


# -- the read -----------------------------------------------------------------------------

def _client(cfg: PaperclipConfig) -> PaperclipClient:
    return PaperclipClient(cfg, timeout=PAPERCLIP_TIMEOUT_S)


async def _audit(client: PaperclipClient, since: str) -> list[dict]:
    rows: list[dict] = []
    for action in ACTIONS:
        cursor = None
        for _ in range(AUDIT_PAGES_MAX):
            page, cursor = await client.agent_actions(action, since, AUDIT_PAGE, cursor)
            rows += [r for r in map(slim_row, page) if r is not None]
            if not cursor:
                break
    return rows


async def _read(cfg: PaperclipConfig, since: str) -> tuple[dict[str, dict], list[dict]]:
    async with _client(cfg) as client:
        issues = issue_index(await client.issues_updated_since(since, ISSUES_LIMIT))
        try:
            rows = await _audit(client, since)
        except PaperclipError as e:
            if e.message not in _REFUSED:
                raise
            rows = [r for r in map(slim_row, await client.activity("issue", ACTIVITY_LIMIT))
                    if r is not None]
    return issues, rows


async def _fetch(cfg: PaperclipConfig) -> dict[str, Any]:
    now = datetime.now(UTC)
    since = (now - LOOKBACK).isoformat().replace("+00:00", "Z")
    try:
        issues, rows = await asyncio.wait_for(_read(cfg, since), FETCH_TIMEOUT_S)
    except TimeoutError:
        return {"ok": False, "error": "Paperclip non ha risposto in tempo", "read_at": now}
    except PaperclipError as e:
        return {"ok": False, "error": f"Paperclip {e.message}", "read_at": now}
    except Exception:
        log.warning("flow: paperclip exchanges read failed", exc_info=True)
        return {"ok": False, "error": "Paperclip: errore di lettura", "read_at": now}
    return {"ok": True, "error": None, "issues": issues, "rows": rows, "read_at": now}


def _unavailable(error: str, read_at: datetime | None = None) -> dict:
    return {"available": False, "note": f"{error}: {UNAVAILABLE}", "read_at": read_at,
            "exchanges": [], "links": []}


async def flow_exchanges(session: AsyncSession, *, now: datetime | None = None) -> dict:
    """{available, note, read_at, exchanges: [event, ...] (oldest first, the last
    LOOKBACK), links: [[a, b], ...] (the pairs that talked)}."""
    now = now or datetime.now(UTC)
    cfg = await load_config(session)
    agents = await smt_agents(session)
    await session.rollback()  # no transaction open during the request (R9)
    off = off_reason(cfg)
    if off is not None:
        return _unavailable(off)
    snap = await paperclip_snapshot(cfg)  # the Paperclip agents (cached with the runs)
    if not snap["ok"]:
        return _unavailable(snap["error"], snap["read_at"])
    node_of = {str(a.get("id")): agent_key(smt_id)
               for smt_id, a in matched_agents(snap["agents"], agents, cfg).items()}
    key = (str(cfg.base_url), str(cfg.company_id), cfg.board_key)
    read = await _reads.get(key, lambda: _fetch(cfg))
    if not read["ok"]:
        return _unavailable(read["error"], read["read_at"])
    events = [e for e in exchange_events(read["rows"], read["issues"], node_of)
              if now - LOOKBACK <= e["ts"] <= now]
    return {"available": True, "note": None, "read_at": read["read_at"], "exchanges": events,
            "links": exchange_links(events)}


async def exchanges_between(session: AsyncSession, since: datetime, until: datetime
                            ) -> list[dict]:
    """The exchanges with since < ts <= until (none when Paperclip is not readable)."""
    data = await flow_exchanges(session, now=until)
    return [e for e in data["exchanges"] if since < e["ts"] <= until]
