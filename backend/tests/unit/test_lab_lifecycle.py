"""The lifecycle of lab strategies from the CEO's `strategy` decisions."""

import uuid
from datetime import UTC, datetime, timedelta

from smtrading.lab.lifecycle import StatusRow, fold

T = datetime(2026, 12, 7, 9, tzinfo=UTC)
P = uuid.uuid4()


def row(ref, status, h, pids=()):
    return StatusRow(ref, status, T + timedelta(hours=h), list(pids))


def test_sperimentale_only_on_lab():
    s = fold([row("LAB-1", "sperimentale", 0, [P])])["LAB-1"]
    assert s.status == "sperimentale" and s.active and s.portfolios == []


def test_sixth_sperimentale_is_ignored():
    states = fold([row(f"LAB-{i}", "sperimentale", i) for i in range(1, 7)])
    assert [states[f"LAB-{i}"].active for i in range(1, 7)] == [True] * 5 + [False]
    assert states["LAB-6"].over_cap


def test_a_freed_place_does_not_wake_the_sixth():
    rows = [row(f"LAB-{i}", "sperimentale", i) for i in range(1, 7)]
    rows.append(row("LAB-1", "ritirata", 10))
    states = fold(rows)
    assert not states["LAB-6"].active and not states["LAB-1"].active
    states = fold([*rows, row("LAB-6", "sperimentale", 11)])
    assert states["LAB-6"].active and not states["LAB-6"].over_cap


def test_new_everywhere_but_real_and_since():
    s = fold([row("LAB-1", "sperimentale", 0), row("LAB-1", "new", 5, [P]),
              row("LAB-1", "new", 6, [P])])["LAB-1"]
    assert s.status == "new" and s.since == T + timedelta(hours=5)
    assert s.portfolios == [P] and s.active and not s.real_asked


def test_new_reale_asks_for_real():
    s = fold([row("LAB-1", "new", 0), row("LAB-1", "new_reale", 5)])["LAB-1"]
    assert s.real_asked and s.active


def test_ritirata_removes():
    s = fold([row("LAB-1", "new", 0), row("LAB-1", "ritirata", 5)])["LAB-1"]
    assert not s.active and s.status == "ritirata"


def test_other_statuses_and_refs_ignored():
    assert fold([row("STR-1", "sperimentale", 0), row("LAB-2", "informativa", 0)]) == {}
