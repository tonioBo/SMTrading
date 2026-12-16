"""E19 «giri semplici», how the cycle views see the controlled runs: with the switch on, the
controlled routines are expected on SMTrading's schedule and a skipped fire is not «mancato»; a
fire neither started nor skipped is told by the sentinel; with the switch off and the Paperclip
trigger off, nobody starts them (told too); the counts per agent and day for Sestante."""

from datetime import UTC, datetime, timedelta

from smtrading.giri import vista
from smtrading.paperclip import cycles
from smtrading.sentinel.checks import cycle_findings

RM = "6a677712-b5a8-463e-a7f1-a51575b22db1"
PM_HOURLY = "c280b745-dfb9-4453-822f-f45444b37128"
NEWS = "b1608af1-2de8-4821-950f-6ae79ff0e321"
AT_1100 = datetime(2026, 12, 16, 10, 0, tzinfo=UTC)  # Wednesday, 11:00 Rome


def _state(*, rm_enabled: bool, read_at: datetime) -> dict:
    return {"read_at": read_at.isoformat(), "error": None, "executions": [], "routines": [
        {"id": RM, "title": "Sentinella rischio (oraria)", "status": "active", "agent_id": "a-rm",
         "triggers": [{"cron": "0 9,11,13,15,16,17,19,21,22 * * 1-5", "tz": "Europe/Rome",
                       "enabled": rm_enabled}]},
        {"id": NEWS, "title": "Scansione notizie (ogni 2 ore)", "status": "active", "agent_id": "a-na",
         "triggers": [{"cron": "0 10-22/2 * * 1-5", "tz": "Europe/Rome", "enabled": True}]},
    ]}


def _giro(rid, fire, esito, **kw):
    return {"routine_id": rid, "fire_at": fire, "esito": esito, "agente": kw.pop("agente", "Risk Manager"),
            "routine": "Sentinella rischio (oraria)", "errore": kw.pop("errore", None), **kw}


def test_switch_off_leaves_the_copy_as_it_is():
    state = _state(rm_enabled=True, read_at=AT_1100)
    assert vista.effective(state, False, []) == state


def test_switch_on_schedules_from_smtrading_and_a_skip_is_covered():
    now = AT_1100 + timedelta(minutes=40)
    state = _state(rm_enabled=False, read_at=now)  # the Paperclip trigger switched off
    eff = vista.effective(state, True, [_giro(RM, AT_1100, "saltato")])
    rm = next(r for r in eff["routines"] if r["id"] == RM)
    assert rm["triggers"] == [{"cron": "0 9,11,13,15,16,17,19,21,22 * * 1-5", "tz": "Europe/Rome",
                               "enabled": True, "giri": True}]
    [skip] = eff["executions"]
    assert skip["routine_id"] == RM and skip["status"] == vista.SKIPPED
    # the sentinel's missed-cycle check leaves the controlled routines to giri_findings
    assert [f for f in cycle_findings(eff, now, "Europe/Rome", {}) if RM in f.key] == []
    assert [f for f in cycle_findings(state, now, "Europe/Rome", {}) if RM in f.key] == []  # trigger off
    # today's view: the skipped run is counted apart, not missing
    view = cycles.today_cycles(eff, now, "Europe/Rome", {})
    row = next(r for r in view["routines"] if r["routine"].startswith("Sentinella"))
    assert (row["expected"], row["done"], row["skipped"]) == (2, 0, 1)
    assert view["skipped"] == 1


def _rm(found):
    return [f for f in found if RM in f.key]  # the PM's fires of these hours are not the test's


def test_a_fire_neither_started_nor_skipped_is_told():
    now = AT_1100 + timedelta(minutes=30)
    rows = [_giro(RM, AT_1100 - timedelta(hours=2), "partito")]  # 09:00 ok; 11:00 no row at all
    [f] = _rm(vista.giri_findings(rows, now, True, "Europe/Rome"))
    assert f.key == f"giro:{RM}:{AT_1100.isoformat()}" and f.kind == "cycle" and f.event
    assert "11:00" in f.title and "né partito né saltato" in f.title
    for esito, word in (("perso", "troppo tardi"), ("errore", "HTTP 502"), ("in_corso", "in corso")):
        [f] = _rm(vista.giri_findings([*rows, _giro(RM, AT_1100, esito, errore="HTTP 502")], now, True,
                                      "Europe/Rome"))
        assert word in f.detail
    assert _rm(vista.giri_findings([*rows, _giro(RM, AT_1100, "saltato")], now, True, "Europe/Rome")) == []
    assert _rm(vista.giri_findings([*rows, _giro(RM, AT_1100, "paperclip")], now, True, "Europe/Rome")) == []
    assert vista.giri_findings([], now, False, "Europe/Rome") == []  # switch off: Paperclip's own check
    # too recent to judge
    assert _rm(vista.giri_findings(rows, AT_1100 + timedelta(minutes=5), True, "Europe/Rome")) == []


def test_nobody_starts_them():
    state = _state(rm_enabled=False, read_at=AT_1100)
    assert vista.nobody_starts(state, False) == ["Sentinella rischio (oraria)"]
    assert vista.nobody_starts(state, True) == []
    assert vista.nobody_starts(_state(rm_enabled=True, read_at=AT_1100), False) == []


def test_counts_per_agent_and_day():
    day_rows = [
        _giro(RM, AT_1100 - timedelta(hours=2), "partito", perche="primo_del_giorno"),
        _giro(RM, AT_1100, "saltato", perche="niente"),
        _giro(RM, AT_1100 + timedelta(hours=2), "paperclip", perche="controllo"),
        _giro(RM, AT_1100 + timedelta(hours=4), "perso"),
        _giro(PM_HOURLY, AT_1100, "saltato", agente="Portfolio Manager", perche="niente"),
    ]
    out = vista.counts(day_rows, datetime(2026, 12, 16).date())
    assert out == [
        {"schema": 1, "giorno": "2026-12-16", "agente": "Portfolio Manager", "previsti": 1, "partiti": 0,
         "saltati": 1, "non_decisi": 0, "partiti_per_motivo": {}},
        {"schema": 1, "giorno": "2026-12-16", "agente": "Risk Manager", "previsti": 4, "partiti": 2,
         "saltati": 1, "non_decisi": 1, "partiti_per_motivo": {"controllo": 1, "primo_del_giorno": 1}},
    ]


def test_fires_before_the_switch_went_on_are_not_judged():
    """Go-live: the fires before the switch went on were Paperclip's (its trigger was still on)."""
    from smtrading.giri.settings import clean_giri, giri_since_of

    now = AT_1100 + timedelta(minutes=30)
    assert len(_rm(vista.giri_findings([], now, True, "Europe/Rome"))) == 2  # 09:00 and 11:00
    [f] = _rm(vista.giri_findings([], now, True, "Europe/Rome", since=AT_1100 - timedelta(minutes=30)))
    assert "11:00" in f.title
    # the switch records when it went on; switched off, the time goes
    on = clean_giri({"on": True}, {}, now=AT_1100)
    assert on == {"on": True, "since": AT_1100.isoformat()} and giri_since_of(on) == AT_1100
    assert clean_giri({"on": True}, on, now=now) == on  # already on: unchanged
    assert clean_giri({"on": False}, on, now=now) == {"on": False}
    assert giri_since_of({"on": False, "since": AT_1100.isoformat()}) is None
    assert giri_since_of({"on": True}) is None  # on, no time (older value): no boundary


# -- revisione 16/12 (6): a started run is matched with its real Paperclip execution --------------

def _exe(created, status, closed=None, rid=RM):
    return {"routine_id": rid, "created_at": created.isoformat(), "status": status,
            "closed_at": closed.isoformat() if closed else None, "identifier": "SAN-1"}


def test_review_execution_of_a_started_run():
    fire = AT_1100
    assert vista.execution_of(RM, fire, [_exe(fire + timedelta(seconds=20), "done")])["status"] == "done"
    assert vista.execution_of(RM, fire, [_exe(fire + timedelta(seconds=20), "done", rid=NEWS)]) is None
    # coalesced into an execution still open at the fire
    open_ = _exe(fire - timedelta(minutes=30), "in_progress")
    assert vista.execution_of(RM, fire, [open_]) is open_
    # an execution closed before the fire is not this run's
    assert vista.execution_of(RM, fire, [_exe(fire - timedelta(minutes=30), "done",
                                              fire - timedelta(minutes=5))]) is None
    assert vista.execution_failed({"status": "cancelled"}) and vista.execution_failed({"status": "blocked"})
    assert not vista.execution_failed({"status": "done"}) and not vista.execution_failed(None)


def _at11(found):
    return [f for f in _rm(found) if AT_1100.isoformat() in f.key]  # the 09:00 fire has no row here


def test_review_started_run_without_execution_or_failed_is_told():
    now = AT_1100 + timedelta(minutes=40)
    rows = [_giro(RM, AT_1100, "partito")]
    told = _at11(vista.giri_findings(rows, now, True, "Europe/Rome", executions=[]))
    assert len(told) == 1 and "nessuna esecuzione" in told[0].detail
    ok = [_exe(AT_1100 + timedelta(seconds=20), "done", AT_1100 + timedelta(minutes=3))]
    assert _at11(vista.giri_findings(rows, now, True, "Europe/Rome", executions=ok)) == []
    told = _at11(vista.giri_findings([_giro(RM, AT_1100, "fallito")], now, True, "Europe/Rome",
                                   executions=[_exe(AT_1100 + timedelta(seconds=20), "cancelled")]))
    assert len(told) == 1 and "non è riuscita" in told[0].detail
    # no fresh copy of the executions (None): the started run is not judged on them
    assert _at11(vista.giri_findings(rows, now, True, "Europe/Rome", executions=None)) == []
    # too recent: the execution may still be on its way
    assert _at11(vista.giri_findings(rows, AT_1100 + timedelta(minutes=10), True, "Europe/Rome",
                                   executions=[])) == []
