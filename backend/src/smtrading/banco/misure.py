"""The measures every model evaluation shares (`newsllm.valuta` and the «banco di prova»): percentages, medians,
llama-server's `timings`, and the 95% intervals (Wilson, bootstrap, paired difference) that keep small
differences from being over-read."""

import math
import random
import statistics
from collections.abc import Callable, Sequence
from typing import Any


def pct(a: float, b: float) -> float | None:
    return round(100 * a / b, 1) if b else None


def arrotonda(x: float) -> float:
    return round(x, 2)


def mediana(xs: list[float | None]) -> float | None:
    vals = [x for x in xs if x is not None]
    return arrotonda(statistics.median(vals)) if vals else None


def media(xs: list[float | None]) -> float | None:
    vals = [x for x in xs if x is not None]
    return arrotonda(statistics.fmean(vals)) if vals else None


def numero(v: Any) -> float | None:
    """A JSON number as float (not a bool), else None."""
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def tok_s(timings: dict[str, Any]) -> tuple[float | None, float | None]:
    """(generation, prompt) tokens per second from llama-server's `timings`."""
    return numero(timings.get("predicted_per_second")), numero(timings.get("prompt_per_second"))


# -- 95% intervals: a score is never read without its noise («banco serio», owner 11/12) ---------------------------

Z95 = 1.959964
BOOTSTRAP_N = 1000
BOOTSTRAP_SEED = 20261211


def wilson(successi: float, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson's 95% interval of a proportion, in % (0–100); `successi` may be fractional (a mean of partial
    scores); None without cases."""
    if n <= 0:
        return None
    p = min(1.0, max(0.0, successi / n))
    den = 1 + z * z / n
    centro = (p + z * z / (2 * n)) / den
    mezzo = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return round(100 * max(0.0, centro - mezzo), 1), round(100 * min(1.0, centro + mezzo), 1)


def intervallo_punteggi(punteggi: list[float]) -> tuple[float, float] | None:
    """The interval of a mean of 0–100 case scores: Wilson on the mean as a proportion (a bounded score has at most
    the variance of a 0/1 one with the same mean, so the interval is conservative)."""
    vals = [p for p in punteggi if p is not None]
    return wilson(sum(vals) / 100, len(vals)) if vals else None


def bootstrap(items: Sequence[Any], statistica: Callable[[Sequence[Any]], float | None],
              n: int = BOOTSTRAP_N, seed: int = BOOTSTRAP_SEED) -> tuple[float, float] | None:
    """Percentile bootstrap 95% interval of `statistica` (F1 and composite scores, which are not means); fixed seed:
    the same run gives the same interval."""
    if not items:
        return None
    rng = random.Random(seed)
    k = len(items)
    vals = []
    for _ in range(n):
        v = statistica([items[rng.randrange(k)] for _ in range(k)])
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    vals.sort()
    return round(vals[int(0.025 * (len(vals) - 1))], 1), round(vals[int(0.975 * (len(vals) - 1))], 1)


def _t975(df: int) -> float:
    """Student's t 97.5% quantile, close enough (within 0.04 for df ≥ 5)."""
    return Z95 + 2.4 / df if df > 0 else float("inf")


def differenza_appaiata(a: Sequence[float], b: Sequence[float]) -> tuple[float, float] | None:
    """95% interval of the mean of (a − b) over the same cases (paired: both models on the same inputs, far more
    sensitive than comparing two intervals)."""
    d = [x - y for x, y in zip(a, b, strict=True)]
    if not d:
        return None
    m = statistics.fmean(d)
    if len(d) < 2:
        return round(m, 1), round(m, 1)
    mezzo = _t975(len(d) - 1) * statistics.stdev(d) / math.sqrt(len(d))
    return round(m - mezzo, 1), round(m + mezzo, 1)
