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
