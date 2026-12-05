"""The data a strategy sees: the job's Parquet files, cut at the run's cutoff by the day each
row became known (``known_at``, UTC)."""

import json
from datetime import date
from pathlib import Path

import pandas as pd

SETS = ("bars_1d", "bars_1m", "ticks", "news", "macro", "sentiment", "predictions", "events",
        "instruments")


class Data:
    """``bars_1d`` is indexed by (symbol, day) with open high low close volume; the other
    sets are plain DataFrames (empty when not requested)."""

    def __init__(self, universe: list[str], frames: dict[str, pd.DataFrame]):
        self.universe = list(universe)
        for name in SETS:
            setattr(self, name, frames.get(name, pd.DataFrame()))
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


def load(job_dir: Path, cutoff: date | None) -> Data:
    req = json.loads((job_dir / "request.json").read_text())
    frames: dict[str, pd.DataFrame] = {}
    for name in SETS:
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
    return Data(req["universe"], frames)
