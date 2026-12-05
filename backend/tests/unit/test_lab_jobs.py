"""The job folders shared with the cage: leftovers are swept (I-7)."""

import asyncio
import os
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from smtrading.lab import jobs, nightly


def _job(root, name, *, done=False, age_s=0.0):
    job = root / name
    (job / "data").mkdir(parents=True)
    (job / "READY").touch()
    if done:
        (job / "DONE").touch()
    t = time.time() - age_s
    for p in (job, job / "data", job / "READY", *(job / "DONE",) * done):
        os.utime(p, (t, t))
    return job


def test_sweep_removes_finished_and_old_jobs_nobody_waits_for(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "LAB_JOBS", tmp_path)
    (tmp_path / ".heartbeat").touch()
    done = _job(tmp_path, "done", done=True)
    old = _job(tmp_path, "old", age_s=4 * 3600)
    young = _job(tmp_path, "young")  # maybe in the cage's hands: it gets DONE, then goes
    mine = jobs.job_dir("mine")
    _job(tmp_path, "mine", done=True)  # its owner is waiting for it
    jobs.sweep()
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == [".heartbeat", "mine", "young"], left
    assert not done.exists() and not old.exists() and young.exists() and mine.exists()
    jobs.cleanup(mine)
    _job(tmp_path, "mine", done=True)  # cleaned once: no longer owned
    jobs.sweep()
    assert sorted(p.name for p in tmp_path.iterdir()) == [".heartbeat", "young"]


async def test_a_cancelled_nightly_build_leaves_no_job_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "LAB_JOBS", tmp_path)
    (tmp_path / ".heartbeat").touch()

    async def half(session, decl, start, end, job):
        (job / "data").mkdir(parents=True)
        raise asyncio.CancelledError

    monkeypatch.setattr(nightly, "build_job_data", half)

    @asynccontextmanager
    async def sm():
        yield None

    strategy = SimpleNamespace(
        ref="LAB-1", code="def signals(data):\n    return {}\n",
        declaration={"universe": ["AAA"], "description": "Compra dopo un calo di prezzo"})
    job = nightly.LabNightly(sm, heartbeat_max_s=60)
    with pytest.raises(asyncio.CancelledError):
        await job._one(strategy, nightly.night_day(nightly._utcnow()))
    assert [p.name for p in tmp_path.iterdir()] == [".heartbeat"]


async def test_the_nightly_job_sweeps_before_each_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "LAB_JOBS", tmp_path)
    _job(tmp_path, "left", done=True)

    class Stop(Exception):
        pass

    async def stop(_):
        raise Stop

    async def nothing():
        return None

    monkeypatch.setattr(nightly.asyncio, "sleep", stop)
    monkeypatch.setattr(nightly, "job_tick", nothing)
    job = nightly.LabNightly(None)
    job.tick = nothing
    with pytest.raises(Stop):
        await job.run()
    assert list(tmp_path.iterdir()) == []
