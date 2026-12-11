"""The measures every model evaluation shares (`newsllm.valuta` and the «banco di prova»): percentages, medians,
llama-server's `timings`."""

import statistics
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
