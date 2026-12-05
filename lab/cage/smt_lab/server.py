"""The cage's service: takes jobs from the shared folder one at a time and runs each run of
the strategy code in a fresh, limited subprocess (no network exists in this container).

Job folder: code.py, request.json, data/*.parquet, then READY (written last by the worker).
The cage writes STARTED when it takes the job, result.json, then DONE, and deletes data/."""

import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(os.environ.get("SMT_LAB_JOBS", "/lab_jobs"))
ENV = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "LC_CTYPE": "C.UTF-8"}


@dataclass(frozen=True)
class Limits:
    cpu_s: int = 1500
    mem_bytes: int = 16 * 2**30
    nproc: int | None = 256
    fsize_bytes: int = 200 * 2**20
    wall_s: int = 1800
    job_s: int = 7200


def _limiter(lim: Limits):
    def apply() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (lim.cpu_s, lim.cpu_s))
        resource.setrlimit(resource.RLIMIT_AS, (lim.mem_bytes, lim.mem_bytes))
        resource.setrlimit(resource.RLIMIT_FSIZE, (lim.fsize_bytes, lim.fsize_bytes))
        if lim.nproc is not None:
            resource.setrlimit(resource.RLIMIT_NPROC, (lim.nproc, lim.nproc))
        os.setsid()
    return apply


def _error(msg: str) -> dict:
    return {"status": "error", "signals": {}, "error": msg}


def run_one(job: Path, name: str, lim: Limits) -> dict:
    out = job / "out" / f"{name}.json"
    with tempfile.TemporaryDirectory(prefix="run-") as cwd:
        t = time.monotonic()
        try:
            p = subprocess.run(
                [sys.executable, "-I", "-m", "smt_lab.run", str(job.resolve()), name],
                cwd=cwd, env=ENV, preexec_fn=_limiter(lim), timeout=lim.wall_s,
                capture_output=True, text=True)
        except subprocess.TimeoutExpired:
            return _error(f"tempo esaurito (oltre {lim.wall_s} s)") | {
                "seconds": time.monotonic() - t}
        secs = time.monotonic() - t
    if out.exists():
        res = json.loads(out.read_text())
    elif p.returncode in (-24, -9):  # SIGXCPU / SIGKILL from the CPU limit
        res = _error(f"tempo esaurito (oltre {lim.cpu_s} s di calcolo)")
    elif "MemoryError" in p.stderr:
        res = _error("memoria esaurita (limite 16 GiB)")
    else:
        res = _error(f"esecuzione interrotta (codice {p.returncode}): {p.stderr[-2000:]}")
    return res | {"seconds": round(secs, 3)}


def process_job(job: Path, lim: Limits = Limits()) -> None:
    req = json.loads((job / "request.json").read_text())
    (job / "out").mkdir(exist_ok=True)
    start = time.monotonic()
    runs: dict[str, dict] = {}
    for r in req["runs"]:
        if time.monotonic() - start >= lim.job_s:
            runs[r["name"]] = _error(f"tempo totale del lavoro esaurito (oltre {lim.job_s} s)")
            continue
        runs[r["name"]] = run_one(job, r["name"], lim)
    tmp = job / "result.json.tmp"
    tmp.write_text(json.dumps({"runs": runs}))
    tmp.rename(job / "result.json")
    shutil.rmtree(job / "data", ignore_errors=True)
    shutil.rmtree(job / "out", ignore_errors=True)
    (job / "DONE").touch()


def pending(root: Path) -> list[Path]:
    jobs = [p for p in root.iterdir() if (p / "READY").exists() and not (p / "DONE").exists()]
    return sorted(jobs, key=lambda p: (p / "READY").stat().st_mtime)


def mark_started(job: Path) -> None:
    """The worker sees the cage took the job (a big job may run long before DONE)."""
    (job / "STARTED").touch()


def serve(root: Path = ROOT, lim: Limits = Limits()) -> None:
    print(f"laboratorio: in ascolto su {root}", flush=True)
    while True:
        try:
            jobs = pending(root)
        except OSError:
            jobs = []
        for job in jobs[:1]:
            try:
                mark_started(job)
                process_job(job, lim)
            except Exception as e:  # noqa: BLE001 - a broken job must not stop the cage
                (job / "result.json").write_text(json.dumps({"error": f"lavoro illeggibile: {e}"}))
                (job / "DONE").touch()
        time.sleep(1)


if __name__ == "__main__":
    serve()
