"""The cage: runs strategy code in a limited subprocess over the job folder's data."""

import json
import math
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from smt_lab import ind
from smt_lab.server import Limits, process_job

D0 = date(2024, 1, 1)
LIMITS = Limits(cpu_s=20, mem_bytes=2 * 2**30, nproc=None, fsize_bytes=200 * 2**20,
                wall_s=30, job_s=120)


def make_job(root: Path, code: str, runs, days=30, symbols=("AAA", "BBB"), extra=None):
    job = root / "job1"
    (job / "data").mkdir(parents=True)
    (job / "code.py").write_text(code)
    rows = [{"symbol": s, "day": D0 + timedelta(days=i), "open": 10.0 + i, "high": 11.0 + i,
             "low": 9.0 + i, "close": 10.5 + i, "volume": 100.0}
            for s in symbols for i in range(days)]
    df = pd.DataFrame(rows)
    df["known_at"] = pd.to_datetime(df["day"]).dt.tz_localize("UTC") + pd.Timedelta(hours=22)
    df.to_parquet(job / "data" / "bars_1d.parquet")
    for name, frame in (extra or {}).items():
        frame.to_parquet(job / "data" / f"{name}.parquet")
    (job / "request.json").write_text(json.dumps({
        "runs": runs, "universe": list(symbols), "start": str(D0),
        "end": str(D0 + timedelta(days=days - 1))}))
    (job / "READY").touch()
    return job


def result(job):
    assert (job / "DONE").exists()
    assert not (job / "data").exists()
    return json.loads((job / "result.json").read_text())["runs"]


SIMPLE = '''
def signals(data):
    out = {}
    for s in data.universe:
        days = data.days(s)
        out[s] = ["buy" if i == 1 else "hold" for i in range(len(days))]
    return out
'''


def test_runs_signals_and_writes_result(tmp_path):
    job = make_job(tmp_path, SIMPLE, [{"name": "full", "cutoff": None}])
    process_job(job, LIMITS)
    r = result(job)["full"]
    assert r["status"] == "ok", r
    assert r["signals"]["AAA"]["2024-01-02"] == "buy"
    assert r["signals"]["BBB"]["2024-01-01"] == "hold"
    assert len(r["signals"]["AAA"]) == 30


def test_dict_by_day_is_accepted(tmp_path):
    code = '''
def signals(data):
    return {s: {d: "sell" for d in data.days(s)} for s in data.universe}
'''
    job = make_job(tmp_path, code, [{"name": "full", "cutoff": None}])
    process_job(job, LIMITS)
    assert set(result(job)["full"]["signals"]["AAA"].values()) == {"sell"}


def test_cutoff_hides_later_rows(tmp_path):
    news = pd.DataFrame({"title": ["early", "late"], "known_at": pd.to_datetime(
        ["2024-01-05T10:00Z", "2024-01-20T10:00Z"])})
    code = '''
def signals(data):
    n = len(data.news)
    return {s: ["buy" if n == 2 else "hold"] * len(data.days(s)) for s in data.universe}
'''
    job = make_job(tmp_path, code, [{"name": "full", "cutoff": None},
                                    {"name": "cut-2024-01-10", "cutoff": "2024-01-10"}],
                   extra={"news": news})
    process_job(job, LIMITS)
    r = result(job)
    assert len(r["full"]["signals"]["AAA"]) == 30
    assert set(r["full"]["signals"]["AAA"].values()) == {"buy"}
    cut = r["cut-2024-01-10"]["signals"]["AAA"]
    assert max(cut) == "2024-01-10" and len(cut) == 10
    assert set(cut.values()) == {"hold"}


def test_python_error_is_reported(tmp_path):
    job = make_job(tmp_path, "def signals(data):\n    return 1 / 0\n",
                   [{"name": "full", "cutoff": None}])
    process_job(job, LIMITS)
    r = result(job)["full"]
    assert r["status"] == "error" and "ZeroDivisionError" in r["error"]
    assert len(r["error"]) <= 4000


def test_missing_function_is_reported(tmp_path):
    job = make_job(tmp_path, "x = 1\n", [{"name": "full", "cutoff": None}])
    process_job(job, LIMITS)
    assert "signals" in result(job)["full"]["error"]


def test_runaway_code_is_killed(tmp_path):
    lim = Limits(**{**LIMITS.__dict__, "cpu_s": 2, "wall_s": 10})
    job = make_job(tmp_path, "def signals(data):\n    while True:\n        pass\n",
                   [{"name": "full", "cutoff": None}, {"name": "again", "cutoff": None}])
    t = time.monotonic()
    process_job(job, lim)
    r = result(job)
    assert r["full"]["status"] == "error" and "tempo esaurito" in r["full"]["error"]
    assert time.monotonic() - t < 30
    job2 = make_job(tmp_path / "next", SIMPLE, [{"name": "full", "cutoff": None}])
    process_job(job2, LIMITS)
    assert result(job2)["full"]["status"] == "ok"


def test_memory_bomb_is_killed(tmp_path):
    job = make_job(tmp_path, "def signals(data):\n    b = bytearray(3 * 2**30)\n    return {}\n",
                   [{"name": "full", "cutoff": None}])
    process_job(job, LIMITS)
    r = result(job)["full"]
    assert r["status"] == "error" and "memoria esaurita" in r["error"]


def test_no_env_and_private_cwd(tmp_path):
    code = '''
import os
def signals(data):
    bad = [k for k in os.environ if k not in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "LC_CTYPE")]
    assert not bad, bad
    assert set(os.listdir(".")) <= {"code.py", "data", "meta.json", "dati.sock"}, os.listdir(".")
    return {s: ["hold"] * len(data.days(s)) for s in data.universe}
'''
    job = make_job(tmp_path, code, [{"name": "full", "cutoff": None}])
    process_job(job, LIMITS)
    assert result(job)["full"]["status"] == "ok", result(job)["full"]


def test_whole_job_time_cap(tmp_path):
    lim = Limits(**{**LIMITS.__dict__, "job_s": 0})
    job = make_job(tmp_path, SIMPLE, [{"name": "full", "cutoff": None}])
    process_job(job, lim)
    assert "tempo totale" in result(job)["full"]["error"]


def test_indicators_match_smtrading_definitions():
    s = pd.Series([1.0, 2, 3, 2, 1, 2, 3, 4, 5, 4])
    assert ind.sma(s, 3).iloc[2] == pytest.approx(2.0)
    e = ind.ema(s, 3)
    assert math.isnan(e.iloc[1]) and e.iloc[2] == pytest.approx(2.0)
    assert e.iloc[3] == pytest.approx(0.5 * 2 + 0.5 * 2.0)
    r = ind.rsi(s, 3)  # changes +1 +1 -1: avg gain 2/3, avg loss 1/3
    assert math.isnan(r.iloc[2]) and r.iloc[3] == pytest.approx(100 - 100 / (1 + 2))
    mid, up, lo = ind.bollinger(pd.Series([1.0, 3.0]), 2, 1)
    assert (mid.iloc[1], up.iloc[1], lo.iloc[1]) == (2.0, 3.0, 1.0)
    h, lo_, c = pd.Series([2.0, 4.0]), pd.Series([1.0, 2.0]), pd.Series([1.5, 3.0])
    a = ind.atr(h, lo_, c, 2)  # TR 1, 2.5 -> mean 1.75 at index 1
    assert a.iloc[1] == pytest.approx(1.75)
    assert ind.ibs(pd.Series([2.0]), pd.Series([2.0]), pd.Series([2.0])).iloc[0] == 50.0


def _minutes(symbol: str, n: int = 10) -> pd.DataFrame:
    ts = pd.date_range("2024-01-05T15:00Z", periods=n, freq="1D")
    return pd.DataFrame({"symbol": symbol, "ts": ts, "open": 1.0, "high": 1.0, "low": 1.0,
                         "close": 1.0, "volume": 1.0, "known_at": ts + pd.Timedelta(minutes=1)})


def heavy_job(root: Path, code: str, runs, sets=None):
    """A job whose minute bars sit in one Parquet per symbol, like the worker writes them."""
    from smt_lab.data import heavy_file
    job = make_job(root, code, runs)
    for name, frames in (sets or {"bars_1m": {"AAA": _minutes("AAA"),
                                              "BBB": _minutes("BBB", 3)}}).items():
        (job / "data" / name).mkdir()
        for sym, frame in frames.items():
            frame.to_parquet(job / "data" / name / heavy_file(sym))
    return job


def test_heavy_sets_read_one_symbol_at_a_time_with_cutoff(tmp_path):
    code = '''
def signals(data):
    a, b = len(data.bars_1m("AAA")), len(data.bars_1m_of("BBB"))
    assert len(data.bars_1m["AAA"]) == a
    assert len(data.ticks("AAA")) == 0 and list(data.ticks("AAA").columns)
    assert data.bars_1m.symbols == ["AAA", "BBB"]
    try:
        data.bars_1m.groupby("symbol")
    except AttributeError as e:
        assert "un simbolo alla volta" in str(e), e
    else:
        raise AssertionError("whole set readable")
    return {s: ["buy" if a == 10 and b == 3 else "hold"] * len(data.days(s))
            for s in data.universe}
'''
    job = heavy_job(tmp_path, code, [{"name": "full", "cutoff": None},
                                     {"name": "cut-2024-01-10", "cutoff": "2024-01-10"}])
    process_job(job, LIMITS)
    r = result(job)
    assert r["full"]["status"] == "ok", r["full"]
    assert set(r["full"]["signals"]["AAA"].values()) == {"buy"}
    assert r["cut-2024-01-10"]["status"] == "ok", r["cut-2024-01-10"]
    assert set(r["cut-2024-01-10"]["signals"]["AAA"].values()) == {"hold"}


def test_heavy_sets_are_loaded_lazily(tmp_path):
    from smt_lab.data import heavy_file, load
    job = heavy_job(tmp_path, SIMPLE, [{"name": "full", "cutoff": None}])
    (job / "data" / "bars_1m" / heavy_file("BBB")).write_bytes(b"not parquet")
    data = load(job, date(2024, 1, 8))  # BBB is never read while loading
    aaa = data.bars_1m("AAA")
    assert len(aaa) == 4 and aaa["known_at"].dt.date.max() <= date(2024, 1, 8)
    assert data.bars_1m("AAA") is aaa  # the last symbol is kept
    with pytest.raises(Exception):  # noqa: B017 - only BBB's own read fails
        data.bars_1m("BBB")
    assert len(data.bars_1m("AAA")) == 4
    assert len(data.bars_1m("ZZZ")) == 0


def test_heavy_set_cache_holds_one_symbol(tmp_path):
    from smt_lab.data import load
    job = heavy_job(tmp_path, SIMPLE, [{"name": "full", "cutoff": None}])
    data = load(job, None)
    data.bars_1m("AAA")
    data.bars_1m("BBB")
    assert list(data.bars_1m._cache) == ["BBB"]


def test_heavy_file_names_are_safe():
    from smt_lab.data import heavy_file
    assert heavy_file("AAPL") == "AAPL.parquet"
    assert "/" not in heavy_file("EUR/USD") and heavy_file("../X") != "../X.parquet"
    assert "/" not in heavy_file("../X")


def test_a_taken_job_is_marked_started(tmp_path):
    from smt_lab import server
    job = tmp_path / "j1"
    job.mkdir()
    (job / "READY").touch()
    calls = []
    server.mark_started(job)
    calls.append((job / "STARTED").exists())
    assert calls == [True]


def _gone(pid: int) -> bool:
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


FORKS = '''
import os, time
def signals(data):
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        if ESCAPE:
            os.setsid()  # leaves the run's process group
            if os.fork():
                os._exit(0)
        os.write(w, str(os.getpid()).encode().ljust(16))
        time.sleep(300)
        os._exit(0)
    pid = int(os.read(r, 16))
    return {s: [str(pid)] * len(data.days(s)) for s in data.universe}
'''


@pytest.mark.parametrize("escape", [False, True])
def test_processes_forked_by_the_code_do_not_survive(tmp_path, escape):
    """I-3: a child forked by the strategy (also one that left the process group) is gone
    once the run is over."""
    job = make_job(tmp_path, f"ESCAPE = {escape}\n" + FORKS,
                   [{"name": "full", "cutoff": None}])
    t = time.monotonic()
    process_job(job, LIMITS)
    r = result(job)["full"]
    assert r["status"] == "ok", r
    pid = int(r["signals"]["AAA"]["2024-01-01"])
    assert _gone(pid), f"processo {pid} ancora vivo"
    assert time.monotonic() - t < 20


def _landlock() -> bool:
    try:
        from smt_lab.sandbox import available
    except ImportError:
        return True  # before the fix: the test must run (and fail)
    return available()


SNOOP = '''
import glob, os
JOB = JOB_PATH
def signals(data):
    seen = []
    for probe in (lambda: open(os.path.join(JOB, "request.json")).read(),
                  lambda: os.listdir(os.path.join(JOB, "data")),
                  lambda: open(os.path.join(JOB, "data", "bars_1d.parquet"), "rb").read(10),
                  lambda: open(os.path.join(JOB, "code.py")).read(),
                  lambda: glob.glob(os.path.join(os.path.dirname(JOB), "*", "request.json")),
                  lambda: open("../request.json").read()):
        try:
            got = probe()
        except OSError:
            continue
        if got:
            seen.append(1)
    return {s: ["buy" if seen else "hold"] * len(data.days(s)) for s in data.universe}
'''


@pytest.mark.skipif(not _landlock(), reason="Landlock non disponibile su questo kernel")
def test_a_run_cannot_reach_the_job_folder(tmp_path):
    """I-4: the strategy reads only its own private copy (cut at its cutoff); the job folder
    (uncut data, request.json, the other runs' results) is out of reach."""
    job = make_job(tmp_path, "", [{"name": "full", "cutoff": None},
                                  {"name": "cut-2024-01-10", "cutoff": "2024-01-10"}])
    (job / "code.py").write_text(SNOOP.replace("JOB_PATH", repr(str(job.resolve()))))
    process_job(job, LIMITS)
    r = result(job)
    for name in ("full", "cut-2024-01-10"):
        assert r[name]["status"] == "ok", r[name]
        assert set(r[name]["signals"]["AAA"].values()) == {"hold"}, name


ARGV = '''
import os, sys
def signals(data):
    seen = repr((sys.argv, os.getcwd(), sorted(os.listdir("."))))
    return {s: [seen] * len(data.days(s)) for s in data.universe}
'''


def test_a_cut_run_cannot_tell_itself_by_argv(tmp_path):
    job = make_job(tmp_path, ARGV, [{"name": "full", "cutoff": None},
                                    {"name": "cut-2024-01-10", "cutoff": "2024-01-10"}])
    process_job(job, LIMITS)
    r = result(job)
    seen = {name: r[name]["signals"]["AAA"]["2024-01-01"] for name in r}
    for name, text in seen.items():
        assert r[name]["status"] == "ok", r[name]
        assert "cut-2024" not in text and "'full'" not in text, text
        assert str(tmp_path) not in text, text
        assert "request.json" not in text, text
    a, b = (eval(seen[n]) for n in ("full", "cut-2024-01-10"))  # our own repr
    assert len(a[0]) == len(b[0]) and a[2] == b[2]  # same shape, same private files


def test_nightly_jobs_go_first(tmp_path):
    """I-5: a NIGHT job (written by the worker's nightly pass) is taken before older jobs."""
    import os

    from smt_lab.server import pending
    old, night = tmp_path / "a-sviluppo", tmp_path / "b-notte"
    for i, job in enumerate((old, night)):
        job.mkdir()
        (job / "READY").touch()
        os.utime(job / "READY", (1000 + i, 1000 + i))
    (night / "NIGHT").touch()
    (tmp_path / ".heartbeat").touch()
    assert pending(tmp_path) == [night, old]


def test_the_cage_beats_while_a_run_is_executing(tmp_path, monkeypatch):
    """I-5: the heartbeat (root/.heartbeat) moves during a long run, so a busy cage is not
    read as a cage down."""
    import threading

    from smt_lab import server
    monkeypatch.setattr(server, "BEAT_S", 0.2, raising=False)
    job = make_job(tmp_path, "import time\ndef signals(data):\n    time.sleep(2.5)\n"
                   "    return {}\n", [{"name": "full", "cutoff": None}])
    beat, seen, stop = tmp_path / ".heartbeat", set(), threading.Event()

    def watch():
        while not stop.is_set():
            if beat.exists():
                seen.add(beat.stat().st_mtime_ns)
            time.sleep(0.05)

    t = threading.Thread(target=watch)
    t.start()
    try:
        process_job(job, LIMITS)
    finally:
        stop.set()
        t.join()
    assert result(job)["full"]["status"] == "ok"
    assert len(seen) >= 5, seen


def test_a_job_whose_folder_vanished_does_not_stop_the_cage(tmp_path, monkeypatch):
    from smt_lab import server
    job = tmp_path / "gone"
    job.mkdir()
    (job / "READY").touch()

    def vanish(j, lim):
        import shutil
        shutil.rmtree(j)
        raise RuntimeError("cartella sparita")

    monkeypatch.setattr(server, "process_job", vanish)
    server.take(job, server.Limits())  # must not raise
    assert not job.exists()


def late_job(root: Path, code: str, runs):
    """AAA has bars from D0; LATE, in the universe too, only from D0 + 20 days (like XLK in the
    DB, whose daily bars begin in 2020)."""
    job = make_job(root, code, runs, symbols=("AAA", "LATE"))
    df = pd.read_parquet(job / "data" / "bars_1d.parquet")
    df = df[(df["symbol"] == "AAA") | (df["day"] >= D0 + timedelta(days=20))]
    df.reset_index(drop=True).to_parquet(job / "data" / "bars_1d.parquet")
    return job


def test_bars_of_a_universe_symbol_without_rows_is_empty(tmp_path):
    from smt_lab.data import load
    job = late_job(tmp_path, SIMPLE, [])
    data = load(job, D0 + timedelta(days=9))
    b = data.bars("LATE")
    assert b.empty and list(b.columns) == ["open", "high", "low", "close", "volume"]
    assert data.days("LATE") == []
    assert len(data.bars("AAA")) == 10
    assert data.bars("NOPE").empty


def test_a_run_with_a_universe_symbol_without_rows_before_the_cut(tmp_path):
    code = '''
def signals(data):
    out = {}
    for s in data.universe:
        b = data.bars(s)
        out[s] = ["buy" if c > 15 else "hold" for c in b["close"]]
    return out
'''
    job = late_job(tmp_path, code, [{"name": "full", "cutoff": None},
                                    {"name": "cut-2024-01-10", "cutoff": "2024-01-10"}])
    process_job(job, LIMITS)
    r = result(job)
    assert r["cut-2024-01-10"]["status"] == "ok", r["cut-2024-01-10"]
    assert r["cut-2024-01-10"]["signals"]["LATE"] == {}
    assert len(r["cut-2024-01-10"]["signals"]["AAA"]) == 10
    assert r["full"]["status"] == "ok", r["full"]
    assert len(r["full"]["signals"]["LATE"]) == 10


def test_cut_hides_snapshot_collected_after_cutoff(tmp_path):
    """The nightly snapshot sets (fundamentals_daily, sestante) are light sets cut on known_at like the others: a
    row collected after midnight UTC is not seen by a run cut the day before."""
    fund = pd.DataFrame({"symbol": ["AAA", "AAA"], "day": [date(2024, 1, 5), date(2024, 1, 8)],
                         "pe": [20.0, 21.0], "known_at": pd.to_datetime(
                             ["2024-01-05T22:50Z", "2024-01-09T00:10Z"])})
    ses = pd.DataFrame({"symbol": ["AAA"], "day": [date(2024, 1, 8)], "tool": ["regime"], "status": ["ok"],
                        "answer": ['{"x": 1}'], "known_at": pd.to_datetime(["2024-01-09T00:10Z"])})
    code = '''
def signals(data):
    seen = (len(data.fundamentals_daily), len(data.sestante))
    sig = "buy" if seen == (2, 1) else "hold" if seen == (1, 0) else "sell"
    return {s: [sig] * len(data.days(s)) for s in data.universe}
'''
    job = make_job(tmp_path, code, [{"name": "full", "cutoff": None},
                                    {"name": "cut-2024-01-08", "cutoff": "2024-01-08"}],
                   days=10, extra={"fundamentals_daily": fund, "sestante": ses})
    process_job(job, LIMITS)
    r = result(job)
    assert set(r["full"]["signals"]["AAA"].values()) == {"buy"}
    assert set(r["cut-2024-01-08"]["signals"]["AAA"].values()) == {"hold"}


def test_cut_hides_classified_news_known_after_cutoff(tmp_path):
    """The local model's classified news (notizie_classificate) is a light set cut on known_at like the others."""
    nc = pd.DataFrame({"title": ["AAA taglia le stime", "AAA indagine"], "simbolo": ["AAA", "AAA"],
                       "grave": [True, True], "known_at": pd.to_datetime(["2024-01-05T12:20Z", "2024-01-09T00:10Z"])})
    code = '''
def signals(data):
    seen = len(data.notizie_classificate)
    sig = "buy" if seen == 2 else "hold" if seen == 1 else "sell"
    return {s: [sig] * len(data.days(s)) for s in data.universe}
'''
    job = make_job(tmp_path, code, [{"name": "full", "cutoff": None},
                                    {"name": "cut-2024-01-08", "cutoff": "2024-01-08"}],
                   days=10, extra={"notizie_classificate": nc})
    process_job(job, LIMITS)
    r = result(job)
    assert set(r["full"]["signals"]["AAA"].values()) == {"buy"}
    assert set(r["cut-2024-01-08"]["signals"]["AAA"].values()) == {"hold"}
