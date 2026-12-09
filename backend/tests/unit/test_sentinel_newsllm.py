"""«Sentinella cieca»: the local model unreachable for more than 2 hours while the US or Milan market is open → one
notice (no reminders), and one «di nuovo attiva» when it answers again; nothing while both markets are closed."""

from datetime import UTC, datetime, timedelta

from smtrading.sentinel import checks, engine
from smtrading.sentinel.engine import Finding

TZ = "Europe/Rome"
T = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)  # 16:00 in Rome, a Tuesday: NYSE and MTA open
ON = {"modello": True, "classificazione": True, "sentinella": True, "recupero": False}


def st(since: datetime | None) -> dict:
    return {"unreachable_since": since.isoformat() if since else None}


def test_no_reminder_when_remind_false():
    state = engine.fresh_state()
    f = Finding(key="k", kind="newsllm", title="ferma", remind=False, resolved_title="di nuovo attiva")
    assert [n.what for n in engine.step(state, [f], T, {"newsllm"})] == ["start"]
    assert engine.step(state, [f], T + timedelta(hours=5), {"newsllm"}) == []


def test_resolved_title_line():
    state = engine.fresh_state()
    f = Finding(key="k", kind="newsllm", title="ferma", remind=False, resolved_title="Sentinella notizie di nuovo attiva")
    engine.step(state, [f], T, {"newsllm"})
    notes = engine.step(state, [], T + timedelta(hours=3), {"newsllm"})
    assert [n.what for n in notes] == ["resolved"]
    _, text = engine.compose(notes, T + timedelta(hours=3), TZ)
    assert "🟢 Sentinella notizie di nuovo attiva (ferma per 3,0 h)" in text
    # an ordinary condition keeps its wording
    state = engine.fresh_state()
    engine.step(state, [Finding(key="x", kind="health", title="Salute")], T, {"health"})
    _, text = engine.compose(engine.step(state, [], T + timedelta(minutes=10), {"health"}), T, TZ)
    assert "🟢 Risolto: Salute" in text


def test_blind_after_2h_market_open():
    out = checks.newsllm_findings(ON, st(T - timedelta(hours=2, minutes=1)), True, T, TZ)
    assert len(out) == 1
    f = out[0]
    assert f.kind == "newsllm" and f.remind is False and f.level == "warning"
    assert f.title == "sentinella notizie ferma: modello locale non raggiungibile da 13:59"
    assert f.resolved_title == "Sentinella notizie di nuovo attiva"
    assert checks.newsllm_findings(ON, st(T - timedelta(hours=1)), True, T, TZ) == []


def test_blind_not_started_market_closed_and_kept_open():
    # markets closed: not covered (None), so an open notice is neither resolved nor started
    assert checks.newsllm_findings(ON, st(T - timedelta(hours=5)), False, T, TZ) is None


def test_back_active_resolves():
    assert checks.newsllm_findings(ON, st(None), False, T, TZ) == []
    assert checks.newsllm_findings(ON, st(None), True, T, TZ) == []


def test_switched_off_starts_nothing_and_does_not_say_active_again():
    """Switched off while blind: not covered (None) — no «di nuovo attiva» line for a sentinel that was switched off;
    it comes when it is on and answering again."""
    for sw in ({**ON, "modello": False}, {**ON, "classificazione": False}):
        assert checks.newsllm_findings(sw, st(T - timedelta(hours=5)), True, T, TZ) is None
        assert checks.newsllm_findings(sw, st(None), True, T, TZ) is None


def test_markets_open():
    assert checks.markets_open(T) is True
    assert checks.markets_open(datetime(2026, 12, 13, 15, 0, tzinfo=UTC)) is False  # Sunday
