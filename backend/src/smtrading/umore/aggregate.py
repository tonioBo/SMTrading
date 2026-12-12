"""The mood of one symbol, day by day (pure): mentions (spam left out), average tone, rumours, spam, the average
mentions of the BASELINE_DAYS before (days without posts count as 0) and the signals:

- `picco_menzioni`: at least MIN_SPIKE mentions and at least SPIKE_RATIO times the baseline;
- `tono_crollato`: at least MIN_TONE mentions and the average tone at least TONE_DROP below the baseline's tone (the
  average tone of the non-spam posts of the BASELINE_DAYS before; needs at least MIN_TONE of them);
- `possibile_pump`: at least MIN_TONE mentions and at least PUMP_SHARE of them rumours.

Numbers as strings with two decimals (the MCP tools' rule for exact values)."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

BASELINE_DAYS = 30
MIN_SPIKE = 10
SPIKE_RATIO = 3
MIN_TONE = 5
TONE_DROP = 1.0
PUMP_SHARE = 1 / 3
SEGNALI = ("picco_menzioni", "tono_crollato", "possibile_pump")
# the signals that make an alert on a title held on a real-money account (the job's Telegram message, the Plancia)
AVVISO_SEGNALI = ("picco_menzioni", "tono_crollato")


@dataclass(frozen=True)
class Lettura:
    giorno: date
    tono: int
    voce: bool
    spam: bool


def _f(v: float | None) -> str | None:
    return None if v is None else f"{v:.2f}"


def giorni(rows: list[Lettura], *, start: date, end: date) -> list[dict[str, Any]]:
    """One entry per day from `start` to `end` (both included), oldest first; `rows` must reach BASELINE_DAYS before
    `start` for the baseline."""
    by_day: dict[date, list[Lettura]] = {}
    for r in rows:
        by_day.setdefault(r.giorno, []).append(r)
    out = []
    d = start
    while d <= end:
        day = by_day.get(d, [])
        good = [r for r in day if not r.spam]
        n = len(good)
        before = [r for k in range(1, BASELINE_DAYS + 1) for r in by_day.get(d - timedelta(days=k), []) if not r.spam]
        base = len(before) / BASELINE_DAYS
        tone = sum(r.tono for r in good) / n if n else None
        base_tone = sum(r.tono for r in before) / len(before) if len(before) >= MIN_TONE else None
        voci = sum(1 for r in good if r.voce)
        segnali = []
        if n >= MIN_SPIKE and n >= SPIKE_RATIO * base:
            segnali.append("picco_menzioni")
        if n >= MIN_TONE and tone is not None and base_tone is not None and tone <= base_tone - TONE_DROP:
            segnali.append("tono_crollato")
        if n >= MIN_TONE and voci >= PUMP_SHARE * n:
            segnali.append("possibile_pump")
        out.append({"giorno": d.isoformat(), "menzioni": n, "tono_medio": _f(tone), "voci": voci,
                    "spam": len(day) - n, "media_30g": _f(base), "rapporto": _f(n / base) if base else None,
                    "segnali": segnali})
        d += timedelta(days=1)
    return out


def titoli_oggi(rows: dict[str, list[Lettura]], *, held: set[str], today: date, limit: int) -> list[dict[str, Any]]:
    """The titles talked about on `today` (the Plancia's tile, owner 12/12): `rows` per symbol, reaching
    BASELINE_DAYS before `today`. Each {simbolo, in_portafoglio (held on a real-money account), avviso (held and an
    AVVISO_SEGNALI signal), menzioni, tono_medio, media_30g, rapporto, segnali}; the alerts first, then any signal,
    then the held ones, then the most mentioned; titles without a mention today left out; at most `limit`."""
    out = []
    for sym, readings in rows.items():
        (day,) = giorni(readings, start=today, end=today)
        if not day["menzioni"]:
            continue
        mine = sym in held
        out.append({"simbolo": sym, "in_portafoglio": mine,
                    "avviso": mine and any(s in day["segnali"] for s in AVVISO_SEGNALI),
                    "menzioni": day["menzioni"], "tono_medio": day["tono_medio"], "media_30g": day["media_30g"],
                    "rapporto": day["rapporto"], "segnali": day["segnali"]})
    out.sort(key=lambda t: (not t["avviso"], not t["segnali"], not t["in_portafoglio"], -t["menzioni"], t["simbolo"]))
    return out[:limit]
