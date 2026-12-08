"""The cage's service: takes jobs from the shared folder one at a time and runs each run of
the strategy code in a fresh, limited subprocess (no network exists in this container).

Job folder: code.py, request.json, data/*.parquet, then READY (written last by the worker).
The cage writes STARTED when it takes the job, result.json, then DONE, and deletes data/.
Jobs with NIGHT (the worker's nightly signals) go before the others. The cage touches
``<root>/.heartbeat`` at least every BEAT_S, also while a run executes: the worker reads a busy
cage as alive, a stale heartbeat as a cage down.

A run never sees the job folder: it gets a private folder (under ``SMT_LAB_PRIVATE``, the
container's tmpfs) with the code, the light sets already cut at its cutoff and a socket
serving the heavy sets one symbol at a time, cut; its name and cutoff are not passed; it locks
itself into that folder with Landlock (:mod:`smt_lab.sandbox`)."""

import ctypes
import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from smt_lab.data import HEAVY, SOCKET, HeavySet, write_private

ROOT = Path(os.environ.get("SMT_LAB_JOBS", "/lab_jobs"))
PRIVATE = os.environ.get("SMT_LAB_PRIVATE") or None  # None: the system's temp folder
HEARTBEAT = ".heartbeat"
BEAT_S = 10.0


def beat(root: Path) -> None:
    try:
        (root / HEARTBEAT).touch()
    except OSError:
        pass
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


def _subreaper() -> None:
    """Orphans of the runs (a process that left the run's group) become our children, so
    :func:`_sweep` finds them."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)  # PR_SET_CHILD_SUBREAPER
    except (OSError, AttributeError):
        pass


def _children() -> list[int]:
    me, out = os.getpid(), []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        if ppid == me:
            out.append(int(entry))
    return out


def _sweep(keep: frozenset[int] = frozenset(), rounds: int = 50) -> None:
    """Kill and reap every child left (the run's grandchildren, reparented to us)."""
    for _ in range(rounds):
        left = [p for p in _children() if p not in keep]
        if not left:
            return
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for pid in left:
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
        time.sleep(0.02)


def _kill_run(p: subprocess.Popen, keep: frozenset[int]) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)  # the run's group (setsid in _limiter)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()
    _sweep(keep)


class _Broker(threading.Thread):
    """Serves the heavy sets to one run, one symbol per request, cut at the run's cutoff."""

    def __init__(self, job: Path, cutoff: date | None, path: Path):
        super().__init__(daemon=True)
        universe = json.loads((job / "request.json").read_text())["universe"]
        self._sets = {n: HeavySet(n, job / "data" / n, cutoff, universe) for n in HEAVY}
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(str(path))
        self._srv.listen(4)
        self._srv.settimeout(0.2)
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.is_set():
            try:
                conn, _ = self._srv.accept()
            except (TimeoutError, OSError):
                continue
            with conn:
                try:
                    self._serve(conn.makefile("rwb"))
                except (OSError, ValueError):
                    pass  # the run went away

    def _serve(self, f) -> None:
        import pyarrow as pa
        from pyarrow import ipc
        while not self._halt.is_set():
            line = f.readline(4096)
            if not line:
                return
            try:
                req = json.loads(line)
                hs = self._sets[str(req["set"])]
                table = pa.Table.from_pandas(hs.read_cut(str(req["symbol"])),
                                             preserve_index=False)
            except Exception as e:  # noqa: BLE001 - the run gets the message
                f.write(json.dumps({"error": str(e)[:500]}).encode() + b"\n")
                f.flush()
                continue
            f.write(b'{"ok": true}\n')
            with ipc.new_stream(f, table.schema) as w:
                w.write_table(table)
            f.flush()

    def stop(self) -> None:
        self._halt.set()
        self._srv.close()
        self.join(timeout=5)


def run_one(job: Path, run: dict, lim: Limits) -> dict:
    """One run in a fresh process group, in its own private folder; whatever it forked dies
    with it. Output goes to an unlinked file, so a grandchild holding it open cannot keep us
    waiting."""
    cutoff = date.fromisoformat(run["cutoff"]) if run.get("cutoff") else None
    _subreaper()
    keep = frozenset(_children())  # not ours to kill (e.g. a test runner's own children)
    with (tempfile.TemporaryDirectory(prefix="run-", dir=PRIVATE,
                                      ignore_cleanup_errors=True) as tmp,
          tempfile.TemporaryFile() as log):
        private = Path(tmp)
        shutil.copyfile(job / "code.py", private / "code.py")
        write_private(job, cutoff, private)
        broker = _Broker(job, cutoff, private / SOCKET)
        t = time.monotonic()
        p = subprocess.Popen(
            [sys.executable, "-I", "-m", "smt_lab.run", str(private)],
            cwd=private, env=ENV, preexec_fn=_limiter(lim), stdin=subprocess.DEVNULL,  # noqa: PLW1509 - no thread yet: broker.start() runs after the fork
            stdout=log, stderr=log)
        broker.start()  # after the fork: no thread while preexec_fn runs
        try:
            while True:
                beat(job.parent)
                left = lim.wall_s - (time.monotonic() - t)
                if left <= 0:
                    raise subprocess.TimeoutExpired(p.args, lim.wall_s)
                try:
                    p.wait(timeout=min(BEAT_S, left))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except subprocess.TimeoutExpired:
            return _error(f"tempo esaurito (oltre {lim.wall_s} s)") | {
                "seconds": time.monotonic() - t}
        finally:
            _kill_run(p, keep)
            broker.stop()
        secs = time.monotonic() - t
        log.seek(0, os.SEEK_END)
        log.seek(max(0, log.tell() - 8000))
        stderr = log.read().decode("utf-8", "replace")
        out = private / "result.json"
        try:
            res = json.loads(out.read_text()) if out.is_file() else None
        except (OSError, ValueError):
            res = None
    if res is not None and isinstance(res, dict):
        pass
    elif p.returncode in (-24, -9):  # SIGXCPU / SIGKILL from the CPU limit
        res = _error(f"tempo esaurito (oltre {lim.cpu_s} s di calcolo)")
    elif "MemoryError" in stderr:
        res = _error("memoria esaurita (limite 16 GiB)")
    else:
        res = _error(f"esecuzione interrotta (codice {p.returncode}): {stderr[-2000:]}")
    return res | {"seconds": round(secs, 3)}


def process_job(job: Path, lim: Limits = Limits()) -> None:
    req = json.loads((job / "request.json").read_text())
    start = time.monotonic()
    runs: dict[str, dict] = {}
    for r in req["runs"]:
        if time.monotonic() - start >= lim.job_s:
            runs[r["name"]] = _error(f"tempo totale del lavoro esaurito (oltre {lim.job_s} s)")
            continue
        beat(job.parent)
        runs[r["name"]] = run_one(job, r, lim)
    tmp = job / "result.json.tmp"
    tmp.write_text(json.dumps({"runs": runs}))
    tmp.rename(job / "result.json")
    shutil.rmtree(job / "data", ignore_errors=True)
    (job / "DONE").touch()


def pending(root: Path) -> list[Path]:
    """Jobs ready and not done: the nightly ones (NIGHT) first, then oldest first."""
    jobs = [p for p in root.iterdir() if (p / "READY").exists() and not (p / "DONE").exists()]
    return sorted(jobs, key=lambda p: (not (p / "NIGHT").exists(), (p / "READY").stat().st_mtime))


def mark_started(job: Path) -> None:
    """The worker sees the cage took the job (a big job may run long before DONE)."""
    (job / "STARTED").touch()


def serve(root: Path = ROOT, lim: Limits = Limits()) -> None:
    from smt_lab.sandbox import abi
    print(f"laboratorio: in ascolto su {root}; Landlock ABI {abi()}"
          + ("" if abi() else " - ASSENTE: le prove non sono isolate dalla cartella del lavoro"),
          flush=True)
    while True:
        beat(root)
        try:
            jobs = pending(root)
        except OSError:
            jobs = []
        for job in jobs[:1]:
            take(job, lim)
        time.sleep(1)


def take(job: Path, lim: Limits) -> None:
    """One job; a broken job, or one whose folder vanished meanwhile (the worker gave up), never stops the cage."""
    try:
        mark_started(job)
        process_job(job, lim)
    except Exception as e:  # noqa: BLE001
        try:
            (job / "result.json").write_text(json.dumps({"error": f"lavoro illeggibile: {e}"}))
            (job / "DONE").touch()
        except OSError:
            pass


if __name__ == "__main__":
    serve()
