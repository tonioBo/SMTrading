"""A deposit booked after a portfolio's last equity point is not yet in its change: the
change net of deposits (`flows_eur`) must not take it out, or the dashboard shows the
deposit as a loss until the next snapshot (Matteo 10/12: «conti reali: -509,76 €» right
after registering a 550 USD deposit)."""

from datetime import UTC, datetime
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import uuid4

from smtrading.performance.history import _item


def _p():
    return SimpleNamespace(id=uuid4(), name="Reale", in_totals=False)


def test_a_deposit_after_the_last_point_is_not_netted_yet():
    t0 = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 10, 15, 6, tzinfo=UTC)
    late = {"ts": datetime(2026, 12, 10, 15, 8, tzinfo=UTC), "eur": D("506.79")}
    item = _item(_p(), [(t0, D("92.36")), (t1, D("95.76"))], None, real=True, flows=[late])
    assert D(item["change_eur"]) == D("3.40")
    assert D(item["flows_eur"]) == D(0)
    assert item["flows"] == [late]  # the chart still sees it, per point


def test_a_deposit_up_to_the_last_point_is_netted():
    t0 = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 10, 15, 12, tzinfo=UTC)
    dep = {"ts": datetime(2026, 12, 10, 15, 8, tzinfo=UTC), "eur": D("506.79")}
    item = _item(_p(), [(t0, D("92.36")), (t1, D("602.55"))], None, real=True, flows=[dep])
    assert D(item["flows_eur"]) == D("506.79")
