"""One run of the strategy code: ``python -I -m smt_lab.run <private_dir>``.

The private folder holds the code, the data already cut at the run's cutoff and the heavy
sets' socket; nothing names the run. The run first locks itself into that folder
(:mod:`smt_lab.sandbox`), then writes ``<private_dir>/result.json`` =
{"status", "signals", "error"}."""

import json
import sys
import traceback
from datetime import date, datetime
from pathlib import Path

from smt_lab import sandbox
from smt_lab.data import Data, load_private

MAX_ERROR = 4000
RESULT = "result.json"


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


def main(private: Path) -> None:
    private = private.resolve()
    sandbox.restrict(private)  # before anything of the strategy's is read
    result = private / RESULT
    try:
        data = load_private(private)
        ns: dict = {"__name__": "strategia"}
        code = (private / "code.py").read_text()
        exec(compile(code, "strategia.py", "exec"), ns)  # noqa: S102 - the cage's purpose
        fn = ns.get("signals")
        if not callable(fn):
            raise NameError("il codice deve definire una funzione signals(data)")  # noqa: TRY004 - a missing name, reported to the agent as such
        res = {"status": "ok", "signals": normalise(fn(data), data), "error": None}
    except MemoryError:
        res = {"status": "error", "signals": {}, "error": "memoria esaurita (limite 16 GiB)"}
    except BaseException:  # noqa: BLE001 - any failure of the agent's code is reported
        tb = traceback.format_exc()
        res = {"status": "error", "signals": {}, "error": tb[-MAX_ERROR:]}
    tmp = private / (RESULT + ".tmp")
    tmp.write_text(json.dumps(res))
    tmp.replace(result)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
