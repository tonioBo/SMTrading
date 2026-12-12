"""The CPU yield to the GPU's regista and the duplicate measure (pure parts of the night)."""

import pytest

from smtrading.ricerca import notte, soglie, valuta


class FakeRedis:
    def __init__(self, data=None, fail=False):
        self.data, self.fail = data or {}, fail

    async def hgetall(self, key):
        if self.fail:
            raise ConnectionError("down")
        assert key == soglie.REGISTA_SCHEDA
        return self.data


async def test_processi_yield(monkeypatch):
    assert await notte.processi(FakeRedis({b"modello": b"qwen", b"sulla_cpu": b"1"})) == 2
    assert await notte.processi(FakeRedis({b"modello": b"qwen", b"sulla_cpu": b"0"})) == 4
    assert await notte.processi(FakeRedis({})) == 4
    assert await notte.processi(FakeRedis(fail=True)) == 4
    assert await notte.processi(None) == 4
    monkeypatch.setattr(soglie, "SPILL_MODELLI", frozenset({"grande"}))
    assert await notte.processi(FakeRedis({b"modello": b"grande"})) == 2


def test_massima_correlazione():
    a = {"X": [0, 1, 1, 0, 1, 0], "Y": [1, 1, 0, 0, 1, 1]}
    assert valuta.massima_correlazione(a, a) == pytest.approx(1)
    assert valuta.massima_correlazione(a, {"Z": [1, 0, 1, 0, 1, 0]}) == 0  # no common symbol
    other = {"X": [1, 0, 0, 1, 0, 1]}
    assert valuta.massima_correlazione(a, other) == pytest.approx(-1)


def test_real_process_pool_evaluates_a_family():
    """The spawn pool pickles the family and its data and returns the outcome (the night's only path in
    production; the integration tests use a synchronous executor)."""
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from smtrading.backtest.runner import zero_fee_rule
    from smtrading.marketdata.types import Bar
    from smtrading.ricerca.spazio import Famiglia

    bars, level, day = [], 100.0, datetime(2020, 1, 1, tzinfo=UTC)
    for i in range(600):
        level += (-2, -2, 1, 1, 1, 1)[i % 6]
        c = Decimal(f"{level:.2f}")
        bars.append(Bar(day + timedelta(days=i), c, c + 1, c - 1, c, Decimal(1000)))
    f = Famiglia(chiave="k", tipo="nuova", strategia="rsi_reversion", base={"period": 2},
                 griglia={"buy_below": [20, 30], "sell_above": [70, 80]}, simboli=("A",), valuta="USD",
                 portafoglio_id=None, genitore_ref=None, genitore_params=None, ricetta={}, nome="x")
    d = valuta.Dati(barre={"A": bars}, commissioni={"A": zero_fee_rule()}, lotti={"A": Decimal(1)}, slippage_bps=5)
    ex = notte.PoolEsecutore(1)
    try:
        h = ex.submit(valuta.valuta_famiglia, f, d, valuta.Precedenti(0, 0.0, 0.0))
        esito = ex.risultato(h)
    finally:
        ex.termina()
    assert esito.chiave == "k" and esito.n > 0 and ex.pronto(h)
