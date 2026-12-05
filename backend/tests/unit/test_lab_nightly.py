"""The nightly lab signals: when they run, which strategies, the streak of bad nights, the
messages and the «Laboratorio» health section (pure parts; the database side is in
tests/integration/test_lab_nightly.py)."""

from datetime import UTC, date, datetime

from smtrading.admin.system_health import BAD, OK, WARN, lab_section
from smtrading.lab import nightly
from smtrading.lab.nightly import (
    ERROR,
    GABBIA,
    NIGHT_OK,
    bad_streak,
    cage_down_text,
    due,
    errors_text,
    runs_on,
    warn_text,
)

WED = date(2026, 12, 2)
SAT = date(2026, 12, 5)


def test_due_after_2240_rome():
    # 22:40 Rome is 21:40 UTC in winter
    assert not due(datetime(2026, 12, 2, 21, 39, tzinfo=UTC))
    assert due(datetime(2026, 12, 2, 21, 40, tzinfo=UTC))
    assert due(datetime(2026, 12, 2, 22, 59, tzinfo=UTC))
    assert nightly.night_day(datetime(2026, 12, 2, 23, 30, tzinfo=UTC)) == date(2026, 12, 3)


def test_weekdays_always_weekend_only_crypto():
    assert runs_on(WED, has_crypto=False) and runs_on(WED, has_crypto=True)
    assert not runs_on(SAT, has_crypto=False)
    assert runs_on(SAT, has_crypto=True)


def test_bad_streak_counts_from_the_newest():
    assert bad_streak([ERROR, GABBIA, NIGHT_OK]) == 2
    assert bad_streak([NIGHT_OK, ERROR]) == 0
    assert bad_streak([]) == 0
    assert bad_streak([GABBIA]) == 1


def test_messages_are_plain_italian():
    assert cage_down_text(["LAB-1", "LAB-2"]) == (
        "🔴 Laboratorio: gabbia ferma, nessun segnale stanotte per 2 strategie (LAB-1, LAB-2)")
    assert cage_down_text(["LAB-1"]).endswith("per 1 strategia (LAB-1)")
    text = errors_text([("LAB-3", "il codice è andato in errore: boom")])
    assert text.startswith("🟠 Laboratorio: codice in errore stanotte")
    assert "• LAB-3: il codice è andato in errore: boom" in text
    assert warn_text("LAB-4") == ("🟠 Laboratorio: LAB-4 senza segnali da 2 giorni di borsa: "
                                  "il CEO decide se chiudere le posizioni")
    for t in (cage_down_text(["LAB-1"]), text, warn_text("LAB-4")):
        assert "Neurograph" not in t


def test_lab_section_without_nights_is_ok():
    s = lab_section([], None, None)
    assert s["status"] == OK and s["cage_up"] is None and s["queued_jobs"] is None


def test_lab_section_cage_down_last_night():
    nights = [("LAB-1", WED, GABBIA, "la gabbia non ha risposto"), ("LAB-2", WED, NIGHT_OK, None)]
    s = lab_section(nights, ("LAB-1", WED, "x"), {"queued": 2, "at": "2026-12-02T21:50:00+00:00"})
    assert s["status"] == WARN and s["cage_up"] is False
    assert s["queued_jobs"] == 2 and s["last_night"] == "2026-12-02"
    assert s["last_error"] == {"ref": "LAB-1", "day": "2026-12-02", "message": "x"}
    assert any("gabbia" in r for r in s["reasons"])
    assert s["status"] != BAD


def test_lab_section_code_error_is_attention():
    nights = [("LAB-1", WED, ERROR, "boom"), ("LAB-2", WED, NIGHT_OK, None)]
    s = lab_section(nights, ("LAB-1", WED, "boom"), {"queued": 0})
    assert s["status"] == WARN and s["cage_up"] is True
    assert any("LAB-1" in r for r in s["reasons"])


def test_lab_section_all_ok():
    s = lab_section([("LAB-1", WED, NIGHT_OK, None)], None, {"queued": 0})
    assert s["status"] == OK and s["cage_up"] is True and s["last_error"] is None


def test_last_due_night_is_the_last_run_day_before_today():
    """I-6: the newest night that should exist by today."""
    from smtrading.lab.nightly import last_due_night
    mon, tue = date(2026, 11, 30), date(2026, 12, 1)
    assert last_due_night(tue, has_crypto=False) == mon
    assert last_due_night(mon, has_crypto=False) == date(2026, 11, 27)  # the Friday
    assert last_due_night(mon, has_crypto=True) == date(2026, 11, 29)  # the Sunday


def test_lab_section_warns_when_the_last_night_is_late():
    """I-6: a night missing since the last due one is attenzione, even if that night was ok."""
    s = lab_section([("LAB-1", WED, NIGHT_OK, None)], None, {"queued": 0},
                    due=date(2026, 12, 4))
    assert s["status"] == WARN and any("04/12" in r for r in s["reasons"]), s
    ok = lab_section([("LAB-1", WED, NIGHT_OK, None)], None, {"queued": 0}, due=WED)
    assert ok["status"] == OK


async def test_a_failed_pass_does_not_tick_the_job(monkeypatch):
    """I-6: «Salute del sistema» sees the nightly job alive only after a pass that worked."""
    ticks = []

    async def tick():
        ticks.append(1)

    class Stop(Exception):
        pass

    async def stop(_):
        raise Stop

    monkeypatch.setattr(nightly, "job_tick", tick)
    monkeypatch.setattr(nightly.asyncio, "sleep", stop)
    job = nightly.LabNightly(None)

    async def broken():
        raise RuntimeError("db down")

    job.tick = broken
    try:
        await job.run()
    except Stop:
        pass
    assert ticks == []

    async def fine():
        return None

    job.tick = fine
    try:
        await job.run()
    except Stop:
        pass
    assert ticks == [1]
