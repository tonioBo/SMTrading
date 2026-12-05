"""One run of the strategy code: ``python -I -m smt_lab.run <job_dir> <run_name>``.
Writes ``<job_dir>/out/<run_name>.json`` = {"status", "signals", "error"}."""

import json
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

from smt_lab.data import Data, load

MAX_ERROR = 4000


def _day(k) -> str:
    if isinstance(k, datetime):
        return k.date().isoformat()
    if isinstance(k, date):
        return k.isoformat()
    if hasattr(k, "date"):  # pandas Timestamp
        return k.date().isoformat()
    return str(k)[:10]


def _value(v) -> str:
    return v if isinstance(v, str) else repr(v)


def normalise(raw, data: Data) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict):
        raise TypeError(f"signals(data) deve restituire un dict, non {type(raw).__name__}")
    out: dict[str, dict[str, str]] = {}
    for sym, val in raw.items():
        days = data.days(str(sym))
        if hasattr(val, "items") and not isinstance(val, list | tuple):
            out[str(sym)] = {_day(k): _value(v) for k, v in val.items()}
            continue
        vals = list(val)
        if len(vals) != len(days):
            raise ValueError(f"{sym}: {len(vals)} segnali per {len(days)} giorni di borsa")
        out[str(sym)] = {d.isoformat(): _value(v) for d, v in zip(days, vals, strict=True)}
    return out


def main(job_dir: Path, name: str) -> None:
    req = json.loads((job_dir / "request.json").read_text())
    run = next(r for r in req["runs"] if r["name"] == name)
    cutoff = date.fromisoformat(run["cutoff"]) if run.get("cutoff") else None
    out_dir = job_dir / "out"
    try:
        data = load(job_dir, cutoff)
        ns: dict = {"__name__": "strategia"}
        code = (job_dir / "code.py").read_text()
        exec(compile(code, "strategia.py", "exec"), ns)  # noqa: S102 - the cage's purpose
        fn = ns.get("signals")
        if not callable(fn):
            raise NameError("il codice deve definire una funzione signals(data)")
        res = {"status": "ok", "signals": normalise(fn(data), data), "error": None}
    except MemoryError:
        res = {"status": "error", "signals": {}, "error": "memoria esaurita (limite 16 GiB)"}
    except BaseException:  # noqa: BLE001 - any failure of the agent's code is reported
        tb = traceback.format_exc()
        res = {"status": "error", "signals": {}, "error": tb[-MAX_ERROR:]}
    (out_dir / f"{name}.json").write_text(json.dumps(res))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
