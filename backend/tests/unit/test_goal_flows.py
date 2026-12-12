"""Goals net of deposits and withdrawals (owner 11/12, pure maths of `goals.progress`): a
deposit never makes a goal reached nor hides a loss, a withdrawal never breaches a
max_loss goal; target_eur and the floor move with the flows."""

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from smtrading.goals.progress import (
    BREACHED,
    ON_TRACK,
    REACHED,
    WITHIN,
    PortfolioPeriod,
    goal_numbers,
    goal_parts,
    round_cents,
    status_of,
)

D = Decimal
AT = datetime(2027, 3, 10)


def _pp(start, current, *flows, pid=None):
    return PortfolioPeriod(pid or uuid4(), D(start), D(current), AT,
                           flows=tuple(D(f) for f in flows))


def test_without_flows_nothing_changes():
    n = goal_numbers("min", D(2), [_pp("1000", "1015")], None)
    assert (n.flows, n.change, n.capital) == (D(0), D(15), D(1000))
    assert round_cents(n.pct) == D("1.50")
    assert n.target_eur == D(1020)


def test_a_deposit_mid_period_with_a_small_gain_is_not_reached():
    n = goal_numbers("min", D(2), [_pp("1000", "1510", "500")], None)
    assert (n.flows, n.change, n.capital) == (D(500), D(10), D(1500))
    assert round_cents(n.pct) == D("0.67")  # the gain only, not +51%
    assert status_of("min", n.pct, D(2), D(50), started=True, ended=False) == ON_TRACK
    assert status_of("min", n.pct, D(2), D(100), started=True, ended=True) != REACHED
    # the equity to reach moves with the deposit: «mancano 20 €», not «superato di 490 €»
    assert n.target_eur == D(1530)
    assert n.target_eur - D(1510) == D(20)


def test_target_and_gap_agree_with_the_status():
    n = goal_numbers("min", D(2), [_pp("1000", "1531", "500")], None)
    assert n.pct > 2 and D(1531) - n.target_eur == D(1)
    assert status_of("min", n.pct, D(2), D(50), started=True, ended=False) == REACHED


def test_a_withdrawal_does_not_breach_max_loss():
    n = goal_numbers("max_loss", D(5), [_pp("1000", "690", "-300")], None)
    assert (n.change, n.capital) == (D(-10), D(1000))
    assert round_cents(n.pct) == D("-1.00")
    assert status_of("max_loss", n.pct, D(5), D(50), started=True, ended=False) == WITHIN
    assert n.target_eur == D(650)  # the floor went down with the withdrawal


def test_a_deposit_does_not_hide_a_loss():
    n = goal_numbers("max_loss", D(5), [_pp("1000", "1400", "500")], None)
    assert n.change == D(-100)
    assert status_of("max_loss", n.pct, D(5), D(50), started=True, ended=False) == BREACHED
    assert n.target_eur == D(1425)  # floor: 1 500 € at work less 5%
    assert D(1400) < n.target_eur


def test_a_portfolio_born_in_the_period():
    n = goal_numbers("min", D(2), [_pp("1000", "1010"), _pp("0", "503", "500")], None)
    assert (n.start, n.current, n.flows) == (D(1000), D(1513), D(500))
    assert (n.change, n.capital) == (D(13), D(1500))
    assert round_cents(n.pct) == D("0.87")


def test_beat_index_compares_the_net_return():
    n = goal_numbers("beat_index", D(0), [_pp("1000", "1510", "500")], D(1))
    assert round_cents(n.pct) == D("0.67")
    assert status_of("beat_index", n.pct, D(0), D(100), started=True, ended=True,
                     benchmark_pct=D(1)) != "avanti"
    assert n.target_eur == D(1515)  # 1 500 € at work grown by the index's 1%


def test_flows_without_a_rate_leave_the_goal_without_figures():
    bad = PortfolioPeriod(uuid4(), D(1000), D(1510), AT, flows=None)
    n = goal_numbers("min", D(2), [bad, _pp("1000", "1010")], None)
    assert (n.flows, n.change, n.capital, n.pct, n.target_eur) == (None,) * 5
    assert goal_parts([bad], {}, None) == []


def test_parts_are_net_and_add_up_exactly():
    a, b, c = uuid4(), uuid4(), uuid4()
    weeks = [_pp("333.333", "836.664", "500", pid=a), _pp("333.333", "234.999", "-100", pid=b),
             _pp("333.334", "333.334", pid=c)]
    n = goal_numbers("min", D(2), weeks, None)
    pct = round_cents(n.pct)
    change = round_cents(n.current) - round_cents(n.start) - n.flows
    parts = goal_parts(weeks, {a: "PRU", b: "AGG", c: "bil"}, pct)
    assert sum(p["change_eur"] for p in parts) == change
    assert sum(p["contribution_pct"] for p in parts) == pct
    by = {p["name"]: p for p in parts}
    assert by["PRU"]["change_eur"] == D("3.33")  # 3,331: the deposit is not in it
    assert by["AGG"]["change_eur"] == D("1.67")  # the withdrawal is not a loss
    # contributions on the capital at work (1 000 € + 500 € deposited)
    assert by["PRU"]["contribution_pct"] == D("0.22")


def test_the_summary_line_names_the_flows_left_out():
    from datetime import date

    from smtrading.goals.progress import progress_line
    p = {"name": "settimanale", "kind": "min", "target_pct": D(2), "portfolio_name": None,
         "period_start": date(2027, 3, 8), "start_eur": D(1000), "target_eur": D(1530),
         "current_eur": D(1510), "pct": D("0.67"), "flows_eur": D(500), "status": "in linea"}
    assert progress_line(p, date(2027, 3, 10)) == (
        "🎯 Obiettivo settimanale +2%: 1.000,00 → 1.530,00 € — attuale 1.510,00 € "
        "(+0,67% · versamenti e prelievi +500,00 € esclusi) · in linea")
    assert "esclusi" not in progress_line({**p, "flows_eur": D(0)}, date(2027, 3, 10))
