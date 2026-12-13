"""The pace of the «notizie modello locale» job: one tick a minute, the tick's own time included (13/12/2026: a full
minute of pause after each 65 s batch of the ripasso left the card idle half the night)."""

import pytest

from smtrading.newsllm import job as job_mod


class _Fine(Exception):
    pass


async def _pausa(monkeypatch, durata: float) -> float:
    """The pause `run` takes after a tick of `durata` seconds."""
    ora = [100.0]
    pause: list[float] = []

    async def tick(self):
        ora[0] += durata

    async def sleep(s):
        pause.append(s)
        raise _Fine

    async def niente():
        return None

    monkeypatch.setattr(job_mod.NewsLlmJob, "safe_tick", tick)
    monkeypatch.setattr(job_mod, "job_tick", niente)
    monkeypatch.setattr(job_mod, "monotonic", lambda: ora[0], raising=False)
    monkeypatch.setattr(job_mod.asyncio, "sleep", sleep)
    with pytest.raises(_Fine):
        await job_mod.NewsLlmJob(None, None).run()
    return pause[0]


@pytest.mark.parametrize(("durata", "attesa"), [(0, 60), (20, 40), (58, 5), (65, 5)])
async def test_the_pause_counts_the_time_of_the_tick(monkeypatch, durata, attesa):
    assert await _pausa(monkeypatch, durata) == pytest.approx(attesa)
