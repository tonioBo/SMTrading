"""Deflated Sharpe Ratio (Bailey & López de Prado, 2014) and the night window."""

import math
from datetime import UTC, date, datetime

import pytest

from smtrading.ricerca import dsr, soglie


def test_paper_example():
    sr0 = dsr.sharpe_atteso_massimo(100, 0.5 / 250)
    assert sr0 == pytest.approx(0.1132, abs=0.0005)
    value = dsr.deflated_sharpe(2.5 / math.sqrt(250), 100, 0.5 / 250, 1250, -3, 10)
    assert value == pytest.approx(0.9004, abs=0.002)


def test_single_trial_is_probabilistic_sharpe():
    assert dsr.sharpe_atteso_massimo(1, 0.01) == 0
    assert dsr.deflated_sharpe(0.0, 1, 0.01, 1000, 0, 3) == pytest.approx(0.5)
    assert dsr.deflated_sharpe(0.1, 1, 0.01, 1000, 0, 3) > 0.99


def test_momenti():
    skew, kurt = dsr.momenti([-1.0, 1.0] * 50)
    assert skew == pytest.approx(0)
    assert kurt == pytest.approx(1)
    assert dsr.momenti([1.0]) == (0.0, 3.0)


def test_varianza_and_giornaliero():
    assert dsr.varianza(3, 6.0, 14.0) == pytest.approx(1.0)  # 1, 2, 3
    assert dsr.varianza(1, 2.0, 4.0) == 0
    assert dsr.giornaliero(math.sqrt(252)) == pytest.approx(1)


def _rome(y, m, d, h, mi):
    return datetime(y, m, d, h, mi, tzinfo=soglie.ROMA).astimezone(UTC)


def test_window():
    assert not soglie.in_finestra(_rome(2026, 12, 12, 22, 29))
    assert soglie.in_finestra(_rome(2026, 12, 12, 22, 30))
    assert soglie.in_finestra(_rome(2026, 12, 13, 3, 0))
    assert soglie.in_finestra(_rome(2026, 12, 13, 6, 29))
    assert not soglie.in_finestra(_rome(2026, 12, 13, 6, 30))
    assert soglie.notte_di(_rome(2026, 12, 13, 3, 0)) == date(2026, 12, 12)
    assert soglie.notte_di(_rome(2026, 12, 12, 23, 0)) == date(2026, 12, 12)
    assert soglie.fine_finestra(_rome(2026, 12, 12, 23, 0)) == _rome(2026, 12, 13, 6, 30)
    # the night the clocks go back (25/10/2026): still 06:30 local
    end = soglie.fine_finestra(_rome(2026, 10, 24, 23, 0))
    assert end.astimezone(soglie.ROMA).hour == 6 and end.astimezone(soglie.ROMA).minute == 30
