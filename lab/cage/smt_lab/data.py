"""The data a strategy sees: the job's Parquet files, cut at the run's cutoff by the day each
row became known (``known_at``, UTC).

The light sets are whole DataFrames (``data.news``, ``data.macro``...). The heavy ones (minute
bars, ticks: up to tens of GB) are in one Parquet per symbol (``data/<set>/<symbol>.parquet``)
and are read only when the code asks for a symbol: ``data.bars_1m("AAPL")`` (or
``data.bars_1m_of("AAPL")``), ``data.ticks("AAPL")``; only the last symbol read is kept."""

import json
from collections import OrderedDict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import quote

import pandas as pd

LIGHT = ("bars_1d", "news", "macro", "sentiment", "predictions", "events", "instruments")
HEAVY = {"bars_1m": ["symbol", "ts", "open", "high", "low", "close", "volume", "known_at"],
         "ticks": ["symbol", "ts", "bid", "ask", "last", "volume", "known_at"]}
SETS = ("bars_1d", "bars_1m", "ticks", "news", "macro", "sentiment", "predictions", "events",
        "instruments")
KEEP = 1  # symbols of a heavy set kept in memory


def heavy_file(symbol: str) -> str:
    """The file name of one symbol of a heavy set (the worker writes the same)."""
    return quote(symbol, safe="") + ".parquet"


class HeavySet:
    """One heavy set, read a symbol at a time: ``s("AAPL")`` or ``s["AAPL"]`` gives that
    symbol's rows known by the cutoff (empty when it has none)."""

    def __init__(self, name: str, folder: Path, cutoff: date | None, universe: list[str]):
        self._name, self._folder, self._cutoff = name, folder, cutoff
        self._single = folder.with_suffix(".parquet")  # a job written before the split
        self._universe = universe
        self._cache: OrderedDict[str, pd.DataFrame] = OrderedDict()

    @property
    def symbols(self) -> list[str]:
        """The universe's symbols that have rows in this set."""
        if self._folder.is_dir():
            return [s for s in self._universe if (self._folder / heavy_file(s)).exists()]
        return list(self._universe) if self._single.exists() else []

    def _read(self, symbol: str) -> pd.DataFrame:
        filters = []
        if self._cutoff is not None:
            filters.append(("known_at", "<", pd.Timestamp(
                datetime.combine(self._cutoff + timedelta(days=1), time(0), tzinfo=UTC))))
        p = self._folder / heavy_file(symbol)
        if not p.exists() and not self._folder.is_dir() and self._single.exists():
            p, filters = self._single, [*filters, ("symbol", "==", symbol)]
        if not p.exists():
            return pd.DataFrame(columns=HEAVY[self._name])
        df = pd.read_parquet(p, filters=filters or None)
        if self._cutoff is not None and len(df):
            df = df[pd.to_datetime(df["known_at"], utc=True).dt.date <= self._cutoff]
        return df.reset_index(drop=True)

    def __call__(self, symbol: str) -> pd.DataFrame:
        symbol = str(symbol)
        if symbol in self._cache:
            self._cache.move_to_end(symbol)
            return self._cache[symbol]
        df = self._read(symbol)
        self._cache[symbol] = df
        while len(self._cache) > KEEP:
            self._cache.popitem(last=False)
        return df

    def __getitem__(self, symbol: str) -> pd.DataFrame:
        return self(symbol)

    def __getattr__(self, attr: str):
        if attr.startswith("_"):
            raise AttributeError(attr)
        raise AttributeError(
            f"data.{self._name} si legge un simbolo alla volta: data.{self._name}(\"SIMBOLO\") "
            f"dà un DataFrame; «{attr}» non esiste sull'insieme intero")

    def __repr__(self) -> str:
        return f"<data.{self._name}: un simbolo alla volta, data.{self._name}(simbolo)>"


class Data:
    """``bars_1d`` is indexed by (symbol, day) with open high low close volume; the other
    light sets are plain DataFrames (empty when not requested); ``bars_1m`` and ``ticks`` are
    :class:`HeavySet` (one symbol per call)."""

    def __init__(self, universe: list[str], frames: dict[str, pd.DataFrame],
                 heavy: dict[str, HeavySet] | None = None):
        self.universe = list(universe)
        for name in LIGHT:
            setattr(self, name, frames.get(name, pd.DataFrame()))
        for name in HEAVY:
            setattr(self, name, (heavy or {}).get(name)
                    or HeavySet(name, Path("/nonexistent") / name, None, self.universe))
        self._days = {s: [] for s in self.universe}
        b = self.bars_1d
        if len(b):
            for sym, grp in b.groupby(level=0, sort=False):
                self._days[sym] = list(grp.index.get_level_values(1))

    def days(self, symbol: str) -> list[date]:
        """The trading days of ``symbol``: one signal per day, in this order."""
        return list(self._days.get(symbol, []))

    def bars(self, symbol: str) -> pd.DataFrame:
        """Daily bars of one symbol, indexed by day."""
        if symbol not in self._days or not len(self.bars_1d):
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        return self.bars_1d.xs(symbol, level=0)

    def bars_1m_of(self, symbol: str) -> pd.DataFrame:
        """Minute bars of one symbol (read now, cut at the run's cutoff)."""
        return self.bars_1m(symbol)

    def ticks_of(self, symbol: str) -> pd.DataFrame:
        """Ticks of one symbol (read now, cut at the run's cutoff)."""
        return self.ticks(symbol)


def load(job_dir: Path, cutoff: date | None) -> Data:
    req = json.loads((job_dir / "request.json").read_text())
    frames: dict[str, pd.DataFrame] = {}
    for name in LIGHT:
        p = job_dir / "data" / f"{name}.parquet"
        if not p.exists():
            continue
        df = pd.read_parquet(p)
        if cutoff is not None and "known_at" in df.columns:
            known = pd.to_datetime(df["known_at"], utc=True).dt.date
            df = df[known <= cutoff]
        if name == "bars_1d":
            df = df.drop(columns=["known_at"], errors="ignore").copy()
            df["day"] = pd.to_datetime(df["day"]).dt.date
            df = df.sort_values(["symbol", "day"]).set_index(["symbol", "day"])
        frames[name] = df.reset_index(drop=True) if name != "bars_1d" else df
    heavy = {name: HeavySet(name, job_dir / "data" / name, cutoff, req["universe"])
             for name in HEAVY}
    return Data(req["universe"], frames, heavy)
