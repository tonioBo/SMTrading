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
    assert os.listdir(".") == [], os.listdir(".")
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
