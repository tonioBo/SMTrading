"""The morning Telegram message of the Ricerca notturna (sent by the worker after RAPPORTO, Rome): what the night
tried, its top 3 new candidates by Deflated Sharpe, the proposals to the CEO and the night's warnings."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

TOP = 3


def _num(v: Any, places: int) -> str | None:
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None
    d = d.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    return f"{d:,.{places}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _intero(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _durata(secondi: int) -> str:
    h, m = divmod(max(int(secondi or 0), 0) // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def riga(i: int, c: Any) -> str:
    m = c.metriche or {}
    oos = m.get("oos") or {}  # what the checks judge; `oos_parametri` was chosen on the whole history, never shown
    parts = []
    cagr = _num(oos.get("cagr_pct"), 1)
    if cagr is not None:
        parts.append(f"{'' if cagr.startswith('-') else '+'}{cagr}%/anno")
    sharpe = _num(oos.get("sharpe"), 2)
    if sharpe is not None:
        parts.append(f"Sharpe {sharpe}")
    fin = str(m.get("finestre_positive") or "")
    if "/" in fin:
        k, n = fin.split("/", 1)
        parts.append(f"{k} finestre su {n} positive")
    dd = _num(oos.get("max_drawdown_pct"), 1)
    if dd is not None:
        parts.append(f"calo massimo {dd}%")
    for label, key in (("originale", "genitore_oos"), ("compra e tieni", "compra_tieni_oos")):
        other = _num((m.get(key) or {}).get("cagr_pct"), 1)
        if other is not None:
            parts.append(f"{label} {'' if other.startswith('-') else '+'}{other}%/anno")
    parts.append(f"DSR {_num(c.dsr, 2)}")
    return f"{i}. {c.ref} «{c.nome}»: " + ", ".join(parts)


def testo(notte: Any, candidate: list, scartate: int, proposte: list) -> str:
    lines = [f"Ricerca notturna del {notte.notte:%d/%m}: {notte.famiglie} famiglie, "
             f"{_intero(notte.combinazioni)} combinazioni provate in {_durata(notte.secondi)}"
             + (" (interrotta a fine finestra: le famiglie rimaste alla prossima notte)."
                if notte.stato == "interrotta" else ".")]
    if candidate:
        lines.append(f"Candidate nuove: {len(candidate)} (scartate {scartate}). Le migliori:")
        best = sorted(candidate, key=lambda c: (-float(c.dsr), c.ref))[:TOP]
        lines += [riga(i, c) for i, c in enumerate(best, 1)]
    else:
        lines.append(f"Nessuna candidata nuova (scartate {scartate}).")
    if proposte:
        lines.append("Proposte al CEO: " + ", ".join(f"{c.ref} «{c.nome}»" for c in proposte))
    lines += [f"Attenzione: {a}" for a in (notte.avvisi or [])]
    return "\n".join(lines)
