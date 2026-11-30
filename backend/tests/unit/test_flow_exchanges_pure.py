"""«Fiume dei flussi»: the exchanges between agents read from Paperclip (pure part). From a
fixture shaped after the real audit and issue lists: who → who, time, short subject; only
the agents with a node; never a comment body or an issue description; stable `pc:` ids;
the agent ↔ agent links they travel; the subject cut short."""

import json
from datetime import UTC, datetime
from pathlib import Path

from smtrading.flow.exchanges import (
    SUBJECT_MAX,
    exchange_events,
    exchange_links,
    issue_index,
    short_subject,
)
from smtrading.flow.map import link_key

FIX = json.loads((Path(__file__).parents[1] / "fixtures" / "paperclip" / "exchanges.json")
                 .read_text())
NODE = {"pc-ceo": "agent:ceo", "pc-pm": "agent:pm", "pc-rm": "agent:rm"}


def _events():
    return exchange_events(FIX["rows"], issue_index(FIX["issues"]), NODE)


def test_who_to_whom_time_and_subject():
    ev = _events()
    got = [(e["id"], e["path"], e["act"], e["issue"]) for e in ev]
    assert got == [
        ("pc:a1", ["agent:ceo", "agent:pm"], "task", "SAN-599"),     # a task for another agent
        ("pc:a11", ["agent:pm", "agent:ceo"], "task", "SAN-600"),
        ("pc:a2", ["agent:pm", "agent:ceo"], "reply", "SAN-599"),    # the assignee answers
        ("pc:a3", ["agent:ceo", "agent:pm"], "comment", "SAN-599"),  # a comment to the assignee
        ("pc:a6", ["agent:pm", "agent:rm"], "handoff", "SAN-610"),   # handed over
    ]
    first = ev[0]
    assert first["ts"] == datetime(2026, 11, 30, 17, 33, 58, 957000, tzinfo=UTC)
    assert first["kind"] == "exchange" and first["who"] == "agent:ceo"
    assert first["act_it"] == "compito" and first["subject"] == "STRATEGIA APPROVATA STR-203 · MOD"
    assert first["hops"] == ["compito SAN-599: STRATEGIA APPROVATA STR-203 · MOD"]
    assert first["outcome"] == "ok" and first["latency_ms"] is None and first["symbol"] is None
    assert {e["act_it"] for e in ev} == {"compito", "risposta", "commento", "passaggio"}


def test_never_a_body_nor_a_description():
    text = json.dumps(_events(), default=str)
    assert "CANARY" not in text
    for e in _events():
        assert set(e) == {"id", "ts", "kind", "who", "path", "hops", "outcome", "latency_ms",
                          "symbol", "act", "act_it", "issue", "subject"}


def test_left_out_users_tools_self_unknown_agents_and_issues():
    ids = {e["id"] for e in _events()}
    # a8 a user, a9 an agent without a node, a10 a tool call, a4 a comment on one's own
    # task opened by a user, a5 a status change, a12 an issue no longer listed
    assert not ids & {"pc:a4", "pc:a5", "pc:a8", "pc:a9", "pc:a10", "pc:a12"}


def test_a_comment_right_after_a_handoff_is_the_same_exchange():
    assert "pc:a7" not in {e["id"] for e in _events()}


def test_subject_cut_short_and_on_one_line():
    [handoff] = [e for e in _events() if e["act"] == "handoff"]
    assert len(handoff["subject"]) <= SUBJECT_MAX and handoff["subject"].endswith("…")
    assert short_subject("  due\nrighe\t  qui ") == "due righe qui"
    assert short_subject(None) == ""


def test_ids_are_stable_and_unique():
    a, b = _events(), _events()
    assert [e["id"] for e in a] == [e["id"] for e in b]
    assert len({e["id"] for e in a}) == len(a)


def test_links_once_per_pair_in_the_maps_order():
    links = exchange_links(_events())
    assert links == [["agent:ceo", "agent:pm"], ["agent:pm", "agent:rm"]]
    # a hop of either direction travels the pair's one link
    assert link_key("agent:pm", "agent:ceo") == "agent:ceo|agent:pm"
    assert link_key("agent:ceo", "agent:pm") == "agent:ceo|agent:pm"


def test_rows_from_the_activity_list_too():
    """The fallback (`/activity`) has the same rows without `entity`: same result."""
    rows = [{k: v for k, v in r.items() if k != "entity"} for r in FIX["rows"]]
    assert ([e["id"] for e in exchange_events(rows, issue_index(FIX["issues"]), NODE)]
            == [e["id"] for e in _events()])


def test_bad_rows_are_skipped():
    rows = [{"id": "x1", "actorType": "agent", "actorId": "pc-ceo", "action": "issue.created",
             "entityId": "i-599", "createdAt": "not a date"},
            {"actorType": "agent", "actorId": "pc-ceo", "action": "issue.created",
             "entityId": "i-599", "createdAt": "2026-11-30T17:00:00Z"},
            "not a row"]
    assert exchange_events(rows, issue_index(FIX["issues"]), NODE) == []
