"""Blind pairwise judgement of free-text outputs (podcast, riassunti): NOT run by default, no model judges.

The deterministic checks of those uses say whether an output is acceptable (Italian, no invented numbers, faithful),
not which one reads better. From a saved report (`modelli-valuta --out`, every case's raw answer in
`dettaglio[].uscita`) `prepara` makes the sheets to judge: for each case and each pair of models, the two outputs as
«A» and «B» in a random (seeded) order, the case's input from the fixture when there is one, and nothing that names
the model; the key goes to a separate file. Whoever judges (Matteo, or us) writes {id: "A" | "B" | "pari"}; `conta`
opens the key and gives each model its wins, losses, ties and the share of points with Wilson's 95% interval.

`python -m smtrading.cli modelli-coppie --rapporto R.json --uso podcast --fogli F.json --chiave K.json` and
`… modelli-coppie --chiave K.json --verdetti V.json`."""

import itertools
import json
import random
from typing import Any

from smtrading.banco import usi
from smtrading.banco.misure import pct, wilson

USI_COPPIE = ("podcast", "riassunti")
VERDETTI = ("A", "B", "pari")


def _ingresso(uso: str, caso: str) -> str | None:
    """The case's input as the model saw it, from the fixture (the DB groups of «riassunti» have none)."""
    try:
        data = usi.casi(uso)
    except FileNotFoundError:
        return None
    for k in data.get("casi", []):
        if k.get("id") != caso:
            continue
        if uso == "podcast":
            return "\n".join(f"- {n['titolo']}" for n in k.get("notizie", []))
        if "dati" in k:
            return f"{k.get('richiesta', '')}\n{json.dumps(k['dati'], ensure_ascii=False)}"
        return k.get("testo")
    return None


def prepara(rep: dict[str, Any], uso: str, seed: int = 0) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
    """(sheets, key) for `uso` of a saved report: every case × every pair of models that both answered it."""
    righe = [r for r in rep["usi"][uso]["righe"] if r.get("stato", "ok") == "ok"]
    uscite: dict[str, dict[str, str]] = {}
    for r in righe:
        for d in r.get("dettaglio") or []:
            if d.get("uscita"):
                uscite.setdefault(d["id"], {})[r["modello"]] = d["uscita"]
    rng = random.Random(seed)
    grezze = []
    for caso in sorted(uscite):
        per_modello = uscite[caso]
        for a, b in itertools.combinations(sorted(per_modello), 2):
            if rng.random() < 0.5:
                a, b = b, a
            grezze.append((caso, a, b))
    rng.shuffle(grezze)
    fogli: dict[str, Any] = {
        "uso": uso,
        "istruzioni": ("Per ogni coppia leggi l'ingresso e le due uscite A e B; scrivi nel file dei verdetti "
                       "{id: \"A\" | \"B\" | \"pari\"}: quale è più fedele all'ingresso, più chiara e più utile. "
                       "I modelli sono nascosti."),
        "coppie": []}
    chiave: dict[str, dict[str, str]] = {}
    for i, (caso, a, b) in enumerate(grezze, 1):
        cid = f"c{i}"
        foglio = {"id": cid, "caso": caso, "A": uscite[caso][a], "B": uscite[caso][b]}
        ing = _ingresso(uso, caso)
        if ing:
            foglio["ingresso"] = ing
        fogli["coppie"].append(foglio)
        chiave[cid] = {"A": a, "B": b}
    return fogli, chiave


def conta(chiave: dict[str, dict[str, str]], verdetti: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Per model: vinte, perse, pari, giudicate, quota_pct (a win 1 point, a tie ½) and its Wilson interval.
    ValueError on an unknown pair or verdict."""
    out: dict[str, dict[str, Any]] = {}

    def m(nome: str) -> dict[str, Any]:
        return out.setdefault(nome, {"vinte": 0, "perse": 0, "pari": 0})

    for cid, v in verdetti.items():
        if cid not in chiave:
            raise ValueError(f"coppia sconosciuta: {cid}")
        if v not in VERDETTI:
            raise ValueError(f"verdetto {v!r} per {cid}: uno fra {', '.join(VERDETTI)}")
        a, b = chiave[cid]["A"], chiave[cid]["B"]
        if v == "pari":
            m(a)["pari"] += 1
            m(b)["pari"] += 1
        else:
            vince, perde = (a, b) if v == "A" else (b, a)
            m(vince)["vinte"] += 1
            m(perde)["perse"] += 1
    for r in out.values():
        n = r["vinte"] + r["perse"] + r["pari"]
        punti = r["vinte"] + r["pari"] / 2
        r.update({"giudicate": n, "quota_pct": pct(punti, n), "intervallo_95": list(wilson(punti, n) or []) or None})
    return dict(sorted(out.items(), key=lambda kv: -(kv[1]["quota_pct"] or 0)))
