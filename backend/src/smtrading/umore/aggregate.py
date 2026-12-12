"""The mood of one symbol, day by day (pure): mentions (spam left out), average tone, rumours, spam, the average
mentions of the BASELINE_DAYS before (days without posts count as 0) and the signals.

The baseline counts only the days the title was actually observed (`osservato_dal`: the day SMTrading first searched
it, `servizio.observed_since`), at most BASELINE_DAYS: a day before the first search is not a quiet day, it is a day
nobody looked (and the posts of those days the first search reaches back to are not in it). Until the title has been
observed MIN_BASELINE_DAYS (`storico_sufficiente` false) there is no baseline: `media_30g` and `rapporto` are null
and the two signals that compare with it never fire (on the first day of collection every title had «0 a day»):

- `picco_menzioni`: at least MIN_SPIKE mentions and at least SPIKE_RATIO times the baseline;
- `tono_crollato`: at least MIN_TONE mentions and the average tone at least TONE_DROP below the baseline's tone (the
  average tone of the non-spam posts of the BASELINE_DAYS before; needs at least MIN_TONE of them);
- `possibile_pump`: at least MIN_TONE mentions and at least PUMP_SHARE of them rumours.

Numbers as strings with two decimals (the MCP tools' rule for exact values)."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

BASELINE_DAYS = 30
MIN_BASELINE_DAYS = 7
MIN_SPIKE = 10
SPIKE_RATIO = 3
MIN_TONE = 5
TONE_DROP = 1.0
PUMP_SHARE = 1 / 3
SEGNALI = ("picco_menzioni", "tono_crollato", "possibile_pump")


@dataclass(frozen=True)
class Lettura:
    giorno: date
    tono: int
    voce: bool
    spam: bool


def _f(v: float | None) -> str | None:
    return None if v is None else f"{v:.2f}"


def giorni(rows: list[Lettura], *, start: date, end: date, osservato_dal: date | None) -> list[dict[str, Any]]:
    """One entry per day from `start` to `end` (both included), oldest first; `rows` must reach BASELINE_DAYS before
    `start` for the baseline; `osservato_dal` is the day the title was first observed (None: never)."""
    by_day: dict[date, list[Lettura]] = {}
    for r in rows:
        by_day.setdefault(r.giorno, []).append(r)
    out = []
    d = start
    while d <= end:
        day = by_day.get(d, [])
        good = [r for r in day if not r.spam]
        n = len(good)
        observed = max(0, min(BASELINE_DAYS, (d - osservato_dal).days)) if osservato_dal else 0
        enough = observed >= MIN_BASELINE_DAYS
        before = [r for k in range(1, observed + 1) for r in by_day.get(d - timedelta(days=k), []) if not r.spam]
        base = len(before) / observed if enough else None
        tone = sum(r.tono for r in good) / n if n else None
        base_tone = sum(r.tono for r in before) / len(before) if enough and len(before) >= MIN_TONE else None
        voci = sum(1 for r in good if r.voce)
        segnali = []
        if base is not None and n >= MIN_SPIKE and n >= SPIKE_RATIO * base:
            segnali.append("picco_menzioni")
        if n >= MIN_TONE and tone is not None and base_tone is not None and tone <= base_tone - TONE_DROP:
            segnali.append("tono_crollato")
        if n >= MIN_TONE and voci >= PUMP_SHARE * n:
            segnali.append("possibile_pump")
        out.append({"giorno": d.isoformat(), "menzioni": n, "tono_medio": _f(tone), "voci": voci,
                    "spam": len(day) - n, "media_30g": _f(base), "rapporto": _f(n / base) if base else None,
                    "giorni_storico": observed, "storico_sufficiente": enough, "segnali": segnali})
        d += timedelta(days=1)
    return out
