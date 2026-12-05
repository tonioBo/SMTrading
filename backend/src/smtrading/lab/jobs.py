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


def job_dir(job_id: str) -> Path:
    return LAB_JOBS / job_id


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


__all__ = ["HEARTBEAT", "LAB_JOBS", "cleanup", "heartbeat_age", "job_dir", "submit", "wait"]
