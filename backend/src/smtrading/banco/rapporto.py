"""The results of the «banco di prova»: one `Risultato` per use × model, the report per use and the «consigliato»
line — a SUGGESTION computed from explicit rules, the owner decides:

among the models with stato «ok» (a «fermato» row, stopped early out of range, is listed but never suggested),
JSON valid ≥ JSON_MIN % (where measured), speed (median seconds per case; tts: seconds per minute of audio) ≤ the use's `max_secondi`, VRAM ≤ VRAM_MAX_MIB when known, score ≥ SOGLIA: the fastest
among the models statistically tied with the best score (`pari_al_migliore`: the paired 95% interval of the
per-case difference does not exclude «no better»; without common cases, overlapping 95% intervals). When no model
has a score (the voice without a transcription): the fastest within the limit.

Every row carries `intervallo_95` next to its score (Wilson on the mean of the case scores, or the use's own
interval: bootstrap for F1 and composite scores) and, in `dettaglio`, each case's raw answer (`uscita`) so outputs
can be compared later (blind pairs: `banco.coppie`)."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from smtrading.banco import usi
from smtrading.banco.misure import arrotonda, differenza_appaiata, intervallo_punteggi, mediana, pct
from smtrading.banco.usi import Uso

JSON_MIN = 90.0
VRAM_MAX_MIB = 15000  # 16 GB less the Windows desktop (~0.8 GB)
SOGLIA = 60.0
PARI = 2.0  # only when a row has neither cases nor an interval
MIN_APPAIATI = 5
ESEMPI = 5

OK, NON_DISPONIBILE, NON_RAGGIUNGIBILE = "ok", "non disponibile", "non raggiungibile"
FERMATO = "fermato"  # stopped early «fuori range» (prove.fuori_range): listed with its motivo, never «consigliato»


@dataclass
class Caso:
    id: str
    punteggio: float | None
    secondi: float | None = None
    json_ok: bool | None = None
    tok_s: float | None = None
    nota: str | None = None
    uscita: str | None = None  # the model's raw answer, kept for comparing outputs


@dataclass
class Risultato:
    uso: str
    modello: str
    stato: str = OK
    motivo: str | None = None
    casi: list[Caso] = field(default_factory=list)
    punteggio: float | None = None  # None: the mean of the cases' scores
    velocita: float | None = None  # None: the median of the cases' seconds
    metriche: dict[str, Any] = field(default_factory=dict)
    vram: dict[str, Any] | None = None
    secondi: dict[str, float | None] | None = None  # None: from the cases
    tok_s: float | None = None
    json_pct: float | None = None
    intervallo: tuple[float, float] | None = None  # None: Wilson on the cases' scores (when the score is their mean)

    def as_dict(self) -> dict[str, Any]:
        scored = [c.punteggio for c in self.casi if c.punteggio is not None]
        punteggio = self.punteggio if self.punteggio is not None else (
            round(sum(scored) / len(scored), 1) if scored else None)
        secs = [c.secondi for c in self.casi]
        secondi = self.secondi or {"primo": arrotonda(secs[0]) if secs and secs[0] is not None else None,
                                   "mediana": mediana(secs)}
        json_cases = [c.json_ok for c in self.casi if c.json_ok is not None]
        intervallo = self.intervallo
        if intervallo is None and self.punteggio is None:
            intervallo = intervallo_punteggi(scored)
        worst = sorted((c for c in self.casi if c.punteggio is not None and c.punteggio < 100),
                       key=lambda c: c.punteggio)[:ESEMPI]
        return {
            "uso": self.uso, "modello": self.modello, "stato": self.stato, "motivo": self.motivo,
            "punteggio": round(punteggio, 1) if punteggio is not None else None,
            "intervallo_95": list(intervallo) if intervallo else None,
            "casi": len(self.casi),
            "secondi": secondi,
            "velocita": self.velocita if self.velocita is not None else secondi["mediana"],
            "token_al_secondo": self.tok_s if self.tok_s is not None else mediana([c.tok_s for c in self.casi]),
            "vram_mib": (self.vram or {}).get("totale"),
            "strati_gpu": (self.vram or {}).get("strati"),
            "json_validi_pct": self.json_pct if self.json_pct is not None else pct(sum(json_cases), len(json_cases)),
            "metriche": self.metriche,
            "esempi": [{"id": c.id, "punteggio": round(c.punteggio, 1), "nota": c.nota} for c in worst],
            "dettaglio": [_dettaglio(c) for c in self.casi],
        }


def _dettaglio(c: Caso) -> dict[str, Any]:
    d: dict[str, Any] = {"id": c.id, "punteggio": None if c.punteggio is None else round(c.punteggio, 1),
                         "secondi": None if c.secondi is None else arrotonda(c.secondi)}
    if c.uscita is not None:
        d["uscita"] = c.uscita
    return d


def pari_al_migliore(migliore: dict[str, Any], r: dict[str, Any]) -> bool:
    """Is `r` statistically tied with `migliore` (the row with the best score)? Paired on the common cases (≥
    MIN_APPAIATI): tied unless the 95% interval of the per-case difference (migliore − r) is all above 0. Else
    overlapping 95% intervals; else less than PARI points apart."""
    if r is migliore or r.get("modello") == migliore.get("modello"):
        return True
    sa = {d["id"]: d["punteggio"] for d in migliore.get("dettaglio") or [] if d.get("punteggio") is not None}
    sb = {d["id"]: d["punteggio"] for d in r.get("dettaglio") or [] if d.get("punteggio") is not None}
    comuni = sorted(sa.keys() & sb.keys())
    if len(comuni) >= MIN_APPAIATI:
        diff = differenza_appaiata([sa[i] for i in comuni], [sb[i] for i in comuni])
        return diff is not None and diff[0] <= 0
    ia, ib = migliore.get("intervallo_95"), r.get("intervallo_95")
    if ia and ib:
        return ib[1] >= ia[0]
    return migliore["punteggio"] - r["punteggio"] < PARI


def consigliato(u: Uso, righe: list[dict[str, Any]]) -> dict[str, Any]:
    """{modello (None: nessuno), motivo}: the rules of the module's docstring."""
    ok = [r for r in righe if r.get("stato") == OK]
    if not ok:
        fermati = [r["modello"] for r in righe if r.get("stato") == FERMATO]
        if fermati:
            return {"modello": None, "motivo": "nessun modello misurato fino in fondo: fermati fuori range "
                                               + ", ".join(fermati)}
        return {"modello": None, "motivo": "nessun modello misurato (motori non disponibili o non raggiungibili)"}
    scartati: list[str] = []
    buoni = []
    for r in ok:
        why = _fuori(u, r)
        if why:
            scartati.append(f"{r['modello']}: {why}")
        else:
            buoni.append(r)
    if not buoni:
        return {"modello": None, "motivo": "nessuno dentro i limiti: " + "; ".join(scartati)}
    scored = [r for r in buoni if r.get("punteggio") is not None]
    if not scored:
        best = min(buoni, key=_vel)
        return {"modello": best["modello"], "motivo": f"il più veloce ({_vel(best)} {u.nota_velocita}); "
                                                      "qualità non misurata"}
    sopra = [r for r in scored if r["punteggio"] >= SOGLIA]
    if not sopra:
        top = max(scored, key=lambda r: r["punteggio"])
        return {"modello": None, "motivo": f"nessuno arriva a {SOGLIA:.0f} punti (il migliore: {top['modello']}, "
                                           f"{top['punteggio']})"}
    top = max(sopra, key=lambda r: (r["punteggio"], -_vel(r)))
    pari = [r for r in sopra if pari_al_migliore(top, r)]
    best = min(pari, key=lambda r: (_vel(r), -r["punteggio"]))
    motivo = f"punteggio {best['punteggio']}{_ic(best)}, {_vel(best)} {u.nota_velocita}"
    if len(pari) > 1:
        motivo += (f"; il più veloce fra i {len(pari)} statisticamente pari al migliore ({top['modello']}, "
                   f"{top['punteggio']}{_ic(top)}): " + ", ".join(r["modello"] for r in pari))
    return {"modello": best["modello"], "motivo": motivo + ". Suggerimento: decide Matteo."}


def _ic(r: dict[str, Any]) -> str:
    ic = r.get("intervallo_95")
    return f" [IC95 {ic[0]}–{ic[1]}]" if ic else ""


def _vel(r: dict[str, Any]) -> float:
    """The speed compared with the limit: `velocita`, else the median seconds; unknown: last."""
    v = r.get("velocita")
    if v is None:
        v = (r.get("secondi") or {}).get("mediana")
    return float("inf") if v is None else v


def _fuori(u: Uso, r: dict[str, Any]) -> str | None:
    j = r.get("json_validi_pct")
    if j is not None and j < JSON_MIN:
        return f"JSON validi {j}% < {JSON_MIN:.0f}%"
    v = _vel(r)
    if v != float("inf") and v > u.max_secondi:
        return f"troppo lento ({v} > {u.max_secondi:g} {u.nota_velocita})"
    vram = r.get("vram_mib")
    if vram is not None and vram > VRAM_MAX_MIB:
        return f"VRAM {vram} MiB > {VRAM_MAX_MIB}"
    return None


def rapporto(righe: list[dict[str, Any]], *, fino_a: datetime, n: int | None) -> dict[str, Any]:
    """{fino_a, n, usi: {id: {nome, idee, tipo, controllo, righe, consigliato}}} in the registry's order."""
    out: dict[str, Any] = {}
    for u in usi.USI:
        mine = [r for r in righe if r["uso"] == u.id]
        if mine:
            out[u.id] = {"nome": u.nome, "idee": list(u.idee), "tipo": u.tipo, "controllo": u.controllo,
                         "righe": mine, "consigliato": consigliato(u, mine)}
    return {"fino_a": fino_a.isoformat(), "n": n, "usi": out}


_COLS = (("modello", "modello"), ("stato", "stato"), ("punteggio", "punti"), ("ic95", "IC95"), ("velocita", "vel."),
         ("primo", "primo s"), ("token_al_secondo", "tok/s"), ("vram_mib", "VRAM"), ("json_validi_pct", "JSON%"),
         ("casi", "casi"))


def _cella(k: str, v: Any) -> str:
    """A table cell: «—» for a missing value, «n.d.» for a VRAM nobody could read (the bus does not expose it)."""
    if v is None:
        return "n.d." if k == "vram_mib" else "—"
    return str(v)


def tabella(rep: dict[str, Any]) -> str:
    """The report as plain text tables, one per use (stderr / Telegram)."""
    blocks = []
    for uid, u in rep["usi"].items():
        cells = [[h for _, h in _COLS]]
        for r in u["righe"]:
            ic = r.get("intervallo_95")
            vals = {**r, "primo": (r.get("secondi") or {}).get("primo"), "ic95": f"{ic[0]}–{ic[1]}" if ic else None}
            cells.append([_cella(k, vals.get(k)) for k, _ in _COLS])
        widths = [max(len(c[i]) for c in cells) for i in range(len(_COLS))]
        lines = ["  ".join(c[i].ljust(widths[i]) for i in range(len(_COLS))).rstrip() for c in cells]
        motivi = [f"  {r['modello']}: {r['motivo']}" for r in u["righe"] if r.get("motivo")]
        c = u["consigliato"]
        blocks.append("\n".join([f"== {uid} — {u['nome']} (idee {', '.join(map(str, u['idee']))}; {u['tipo']})",
                                 *lines, *motivi,
                                 f"consigliato: {c['modello'] or 'nessuno'} — {c['motivo']}"]))
    return "\n\n".join(blocks)
