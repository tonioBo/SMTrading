"""The «notizie» use scored against a GOLD set (owner 11/12: «il confronto sia fatto seriamente»).

Before, `notizie` scored the agreement with the cards saved in the database — written by the current model
(qwen3-4b-instruct-2507): the reference was the 4B itself, and a better model lost points for correcting it. The gold
set (`casi/notizie_oro.json`, or `--oro FILE`) is 200 real news of our database labelled BLIND by hand with the app's
own definitions (`newsllm.prompt` r3-arricchito-1): {versione, creato, criteri, voci: [{news_id, titolo, sommario,
pubblicata, fonte, provider, etichette_fonte, etichette: {simbolo (null; alternatives «GOOGL|GOOG» accepted), titoli,
tipo, direzione, grave_negativa, importanza}, ambiguo, nota}]}. An `ambiguo` item names the doubtful field in its
note («[ambiguo: tipo: …]», or `campi_ambigui`): only that field is left out of the strict score (all of them when
the note names none).

Each item is read as the job reads it (`newsllm.valuta.read_one`: the CURRENT prompt, the stored title, the
provider's tags and summary as in the file, the symbol verified in code, the analysts' rule) and compared on:
`simbolo` after the code's check, `tipo`, `direzione`, `importanza` (exact; ±1 reported too) and the MODEL's grave
flag (`grave_negativa`: the code rule on top is the same for every model; the final grave the alerts act on,
`rules.final_grave`, is reported apart).

Score (0–100) = 60% × the mean accuracy of simbolo, tipo, direzione, importanza + 40% × the F2 of grave (recall
weighted more: a missed grave is worse than a false alarm; and «never grave» cannot score well); its 95% interval by
bootstrap over the news. Per case (for the paired tie test of the report): 15 points per field right + 40 for grave,
over the fields not ambiguous, scaled to 100. Secondary only: the agreement with the saved cards
(`secondario_accordo_salvate`) and, as a reference, the saved cards themselves on the gold set (`salvate_contro_oro`:
how the model in production does)."""

import json
import re
from pathlib import Path
from typing import Any

from smtrading.banco import usi
from smtrading.banco.controlli import prec_rec
from smtrading.banco.misure import bootstrap, numero, pct, wilson
from smtrading.banco.rapporto import Caso
from smtrading.newsllm import rules

FILE = usi.CASI_DIR / "notizie_oro.json"
CAMPI = ("simbolo", "tipo", "direzione", "importanza")
TUTTI = (*CAMPI, "grave")
PESO_GRAVE = 0.4
BETA = 2.0  # F-beta of grave: recall counts BETA times as much as precision
PUNTI_CASO = {"simbolo": 15, "tipo": 15, "direzione": 15, "importanza": 15, "grave": 40}
MAX_DISACCORDI = 60
_AMBIGUO = re.compile(r"\[ambiguo:\s*([a-z_]+)")


def carica(path: str | Path | None = None) -> dict[str, Any] | None:
    """The gold set ({versione, voci, …}); None when the file is not there."""
    p = Path(path) if path else FILE
    if not p.is_file():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def etichette(v: dict[str, Any]) -> dict[str, Any]:
    """The gold labels of one item with `grave` (the file's `grave_negativa`, the model's flag)."""
    e = dict(v["etichette"])
    e["grave"] = bool(e.get("grave_negativa", e.get("grave")))
    return e


def ambigui(v: dict[str, Any]) -> set[str]:
    """The fields of an item left out of the strict score."""
    if not v.get("ambiguo"):
        return set()
    campi = set(v.get("campi_ambigui") or []) | {c for c in _AMBIGUO.findall(v.get("nota") or "") if c in TUTTI}
    return campi & set(TUTTI) or set(TUTTI)


def scheda(lettura: Any, titolo: str) -> dict[str, Any] | None:
    """The fields compared, from a `newsllm.valuta.Reading` (None: no valid answer). `grave` is the model's flag,
    `grave_finale` what the alerts act on."""
    if lettura is None or not getattr(lettura, "ok", False):
        return None
    gm, gr = bool(lettura.grave_modello), bool(lettura.grave_regola)
    return {"simbolo": lettura.simbolo, "simbolo_modello": lettura.simbolo_modello, "tipo": lettura.tipo,
            "direzione": lettura.direzione, "importanza": lettura.importanza, "grave": gm,
            "grave_finale": rules.final_grave(titolo, grave_modello=gm, grave_regola=gr)}


def giusto(campo: str, atteso: Any, letto: Any) -> bool:
    if campo in ("simbolo", "simbolo_modello"):
        if atteso is None:
            return letto is None
        alternative = {a.strip().upper() for a in str(atteso).split("|") if a.strip()}
        return isinstance(letto, str) and letto.strip().upper() in alternative
    if campo in ("grave", "grave_finale"):
        return bool(atteso) is bool(letto)
    return atteso == letto


def f_beta(coppie: list[tuple[bool, bool]], beta: float = BETA) -> dict[str, Any]:
    """`controlli.prec_rec` plus F-beta, false alarms and misses."""
    m = prec_rec(coppie)
    p, r = m["precisione"], m["richiamo"]
    b2 = beta * beta
    m[f"f{beta:g}"] = round((1 + b2) * p * r / (b2 * p + r), 1) if (b2 * p + r) else 0.0
    m["falsi_allarmi"] = sum(1 for a, x in coppie if x and not a)
    m["mancati"] = sum(1 for a, x in coppie if a and not x)
    m["oro_gravi"] = sum(1 for a, _ in coppie if a)
    return m


Riga = tuple[dict[str, Any], dict[str, Any] | None, set[str]]  # (gold labels, card, ambiguous fields)


def _composto(righe: list[Riga]) -> float | None:
    """60% mean field accuracy (each over the items where it is not ambiguous) + 40% grave F-beta."""
    acc = []
    for c in CAMPI:
        validi = [(e, s) for e, s, amb in righe if c not in amb]
        if validi:
            acc.append(sum(1 for e, s in validi if s is not None and giusto(c, e[c], s[c])) / len(validi))
    gc = [(e["grave"], bool(s and s["grave"])) for e, s, amb in righe if "grave" not in amb]
    if not acc and not gc:
        return None
    fb = f_beta(gc)[f"f{BETA:g}"] if gc else None
    parti = [(1 - PESO_GRAVE, 100 * sum(acc) / len(acc))] if acc else []
    if fb is not None:
        parti.append((PESO_GRAVE, fb))
    return round(sum(w * x for w, x in parti) / sum(w for w, _ in parti), 1)


def _accordo(coppie: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    campi = {}
    for c in TUTTI:
        uguali = sum(1 for a, b in coppie if giusto(c, a[c], b[c]))
        campi[c] = {"uguali": uguali, "su": len(coppie), "pct": pct(uguali, len(coppie))}
    return {"su": len(coppie), "campi": campi}


def valuta(letture: list[tuple[dict[str, Any], Any]], salvate: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """`letture`: (gold item, Reading or None) in order; `salvate`: {news_id: saved card {simbolo, tipo, direzione,
    importanza, grave (the model's flag)}}. → {punteggio, intervallo, casi: [Caso], metriche}."""
    casi: list[Caso] = []
    righe: list[Riga] = []
    disaccordi = []
    for v, lett in letture:
        e, amb = etichette(v), ambigui(v)
        s = scheda(lett, v["titolo"])
        righe.append((e, s, amb))
        ok = {c: s is not None and giusto(c, e[c], s[c]) for c in TUTTI}
        valutati = [c for c in TUTTI if c not in amb]
        peso = sum(PUNTI_CASO[c] for c in valutati)
        punti = round(100 * sum(PUNTI_CASO[c] for c in valutati if ok[c]) / peso, 1) if peso else None
        sbagliati = {c: {"oro": e[c], "modello": None if s is None else s[c], "ambiguo": c in amb}
                     for c in TUTTI if not ok[c]}
        if sbagliati and s is not None:
            disaccordi.append({"news_id": v["news_id"], "titolo": v["titolo"], "nota_oro": v.get("nota") or None,
                               "campi": sbagliati})
        nota = None
        if s is None:
            nota = f"risposta non valida: {getattr(lett, 'errore', None) or 'nessuna risposta'}"
        elif sbagliati:
            nota = "; ".join(f"{c}: oro {d['oro']!r}, modello {d['modello']!r}" + (" (ambiguo)" if d["ambiguo"] else "")
                             for c, d in sbagliati.items())
        casi.append(Caso(str(v["news_id"]), punti, getattr(lett, "seconds", None), s is not None,
                         numero(getattr(lett, "tok_s", None)), nota,
                         uscita=json.dumps(s, ensure_ascii=False) if s is not None else None))
    disaccordi.sort(key=lambda d: (not any(c == "grave" and not x["ambiguo"] for c, x in d["campi"].items()),
                                   all(x["ambiguo"] for x in d["campi"].values())))
    campi: dict[str, Any] = {}
    for c in (*CAMPI, "simbolo_modello"):
        chiave = "simbolo" if c == "simbolo_modello" else c
        validi = [(e, s) for e, s, amb in righe if chiave not in amb]
        uguali = sum(1 for e, s in validi if s is not None and giusto(c, e[chiave], s[c]))
        campi[c] = {"uguali": uguali, "su": len(validi), "pct": pct(uguali, len(validi)),
                    "intervallo_95": wilson(uguali, len(validi))}
    validi = [(e, s) for e, s, amb in righe if "importanza" not in amb]
    vicini = sum(1 for e, s in validi if s is not None and isinstance(s["importanza"], int)
                 and abs(s["importanza"] - e["importanza"]) <= 1)
    campi["importanza_entro_1"] = {"uguali": vicini, "su": len(validi), "pct": pct(vicini, len(validi))}
    gc = [(e["grave"], bool(s and s["grave"])) for e, s, amb in righe if "grave" not in amb]
    grave = f_beta(gc)
    grave["intervallo_95_f2"] = bootstrap(gc, lambda xs: f_beta(list(xs))[f"f{BETA:g}"])
    grave_finale = f_beta([(e["grave"], bool(s and s["grave_finale"])) for e, s, amb in righe if "grave" not in amb])
    per_id = {v["news_id"]: (etichette(v), s) for (v, _), (_, s, _) in zip(letture, righe, strict=True)}
    sec = [(s, salvate[i]) for i, (_, s) in per_id.items() if s is not None and i in salvate]
    base_righe = [(e, salvate[i], amb) for (v, _), (e, _, amb) in zip(letture, righe, strict=True)
                  if (i := v["news_id"]) in salvate]
    salvate_oro = _accordo([(e, s) for e, s, _ in base_righe])
    salvate_oro["punteggio"] = _composto(base_righe)
    return {
        "punteggio": _composto(righe),
        "intervallo": bootstrap(righe, _composto),
        "casi": casi,
        "metriche": {
            "oro": {"voci": len(letture), "ambigue": sum(1 for _, _, a in righe if a),
                    "formula": f"60% accuratezza media di simbolo, tipo, direzione, importanza + 40% F{BETA:g} del "
                               "grave del modello; i campi ambigui fuori dal conteggio"},
            "campi": campi, "grave": grave, "grave_finale": grave_finale,
            "disaccordi": disaccordi[:MAX_DISACCORDI], "disaccordi_totali": len(disaccordi),
            "secondario_accordo_salvate": _accordo(sec),
            "salvate_contro_oro": salvate_oro,
        },
    }
