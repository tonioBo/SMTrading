"""A report's change net of the deposits and withdrawals (pure maths of `reports.period`):
a deposit is never a gain, a withdrawal never a loss."""

from decimal import Decimal as D

from smtrading.reports.period import net_of_flows


def test_without_flows_the_change_is_end_minus_start():
    assert net_of_flows(D(1000), D(1030), []) == {
        "flows_eur": D(0), "change_eur": D(30), "capital_eur": D(1000),
        "return_pct": D("3.0000")}


def test_a_deposit_mid_week_is_not_a_gain():
    r = net_of_flows(D(100), D(605), [D(500)])
    assert r["flows_eur"] == D(500)
    assert r["change_eur"] == D(5)
    assert r["capital_eur"] == D(600)  # the start plus what was deposited
    assert r["return_pct"] == D("0.8333")


def test_a_withdrawal_is_not_a_loss():
    r = net_of_flows(D(1000), D(702), [D(-300)])
    assert (r["flows_eur"], r["change_eur"], r["capital_eur"]) == (D(-300), D(2), D(1000))
    assert r["return_pct"] == D("0.2000")


def test_a_portfolio_born_in_the_week_has_a_sane_percentage():
    r = net_of_flows(D(0), D(503), [D(500)])
    assert (r["change_eur"], r["capital_eur"], r["return_pct"]) == (D(3), D(500), D("0.6000"))
    late = net_of_flows(D(0), D("500.02"), [D(500)])  # deposited minutes before the end
    assert late["return_pct"] == D("0.0040")


def test_no_capital_no_percentage():
    assert net_of_flows(D(0), D(0), [])["return_pct"] is None
    assert net_of_flows(D(0), D(5), [])["return_pct"] is None
