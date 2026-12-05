"""The job folder shared with the cage (volume ``lab_jobs``). The worker writes the data, the
code and the request, then ``READY``; the cage writes ``result.json``, then ``DONE``. The
worker never runs the code. ``NIGHT`` (nightly signals) puts a job before the others; the cage
touches ``.heartbeat`` in the root at least every 10 s while it lives."""

import asyncio
import json
import os
import shutil
import time
from pathlib import Path

from smtrading.common.errors import ErrorCode, SMTError

LAB_JOBS = Path(os.environ.get("SMT_LAB_JOBS_DIR", "/lab_jobs"))


STALE_S = 3 * 3600  # older than any wait: nobody reads it any more
_owned: set[str] = set()  # job folders a coroutine of this process is filling or waiting for


def job_dir(job_id: str) -> Path:
    """A new job folder, owned by the caller until :func:`cleanup`."""
    _owned.add(job_id)
    return LAB_JOBS / job_id


def sweep(now: float | None = None) -> int:
    """Remove leftover job folders: done ones nobody waits for, and any not ours older than
    STALE_S (the worker died, or stopped while writing). Folders in the cage's hands and not
    done yet stay: they get DONE, then the next sweep removes them."""
    now = time.time() if now is None else now
    removed = 0
    try:
        entries = list(LAB_JOBS.iterdir())
    except OSError:
        return 0
    for job in entries:
        if job.name.startswith(".") or not job.is_dir() or job.name in _owned:
            continue
        try:
            age = now - max(p.stat().st_mtime for p in (job, *job.iterdir()))
        except (OSError, ValueError):
            continue
        if (job / "DONE").exists() or age > STALE_S:
            cleanup(job)
            removed += 1
    return removed


HEARTBEAT = ".heartbeat"


def heartbeat_age() -> float | None:
    """Seconds since the cage last showed it is alive (None: never)."""
    try:
        return max(0.0, time.time() - (LAB_JOBS / HEARTBEAT).stat().st_mtime)
    except OSError:
        return None


def submit(job: Path, code: str, request: dict, *, night: bool = False) -> None:
    job.mkdir(parents=True, exist_ok=True)
    (job / "code.py").write_text(code, encoding="utf-8")
    (job / "request.json").write_text(json.dumps(request), encoding="utf-8")
    if night:
        (job / "NIGHT").touch()
    (job / "READY").touch()  # last: the cage only takes complete jobs


def cleanup(job: Path) -> None:
    shutil.rmtree(job, ignore_errors=True)
    _owned.discard(job.name)


async def wait(job: Path, timeout_s: float, poll_s: float = 0.2) -> dict:
    """The cage's result (the job folder is deleted); SMTError when it does not answer."""
    deadline = time.monotonic() + timeout_s
    try:
        while not (job / "DONE").exists():
            if time.monotonic() >= deadline:
                raise SMTError(ErrorCode.INVALID_ORDER,
                               f"la gabbia del Laboratorio non ha risposto in {timeout_s:g} s",
                               {"field": "gabbia"})
            await asyncio.sleep(poll_s)
        result = json.loads((job / "result.json").read_text(encoding="utf-8"))
    finally:
        cleanup(job)
    if "runs" not in result:
        raise SMTError(ErrorCode.INVALID_ORDER,
                       f"la gabbia non ha potuto eseguire il lavoro: {result.get('error')}",
                       {"field": "gabbia"})
    return result["runs"]


__all__ = ["HEARTBEAT", "LAB_JOBS", "cleanup", "heartbeat_age", "job_dir", "submit", "sweep",
           "wait"]
