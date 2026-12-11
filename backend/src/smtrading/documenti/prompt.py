"""The questions of uso 6 to the local model and the card built from its answers (spec
2026-12-11-documenti-societari-design).

- `request_pezzo`: one piece of a document → {fatti: [{testo, numeri}], segnali_allarme: [{tipo, citazione}],
  impatto, motivo} (JSON schema, temperature 0);
- `request_sintesi`: with several pieces, the verified facts and red flags → {impatto, motivo};
- `scheda`: the card. A fact stays only if every number it carries (in `numeri` or written in its text) is in the
  document verbatim (`testo.numero_presente`); a model's red flag only with a quote found in the document; the
  rules' red flags (`testo.allarmi_regola`) always. The model reads and reports: it never decides anything."""

import json
from dataclasses import dataclass, field
from typing import Any

from smtrading.documenti import testo

PROMPT_VERSION = "doc1"
IMPATTI = ("positivo", "negativo", "neutro")
ALLARMI = testo.ALLARMI
MAX_TOKENS = 1200
MAX_FATTI = 12
FATTO_MAX = 240
MOTIVO_MAX = 200
CITAZIONE_MAX = 300

SYSTEM = (
    "Sei un analista che legge documenti ufficiali di società quotate (8-K, 10-Q, 10-K, prospetti, comunicati "
    "stampa) e ne estrae una scheda in italiano. Regole:\n"
    "- fatti: al massimo 8 fatti chiave del pezzo (risultati, dividendi, riacquisti di azioni, aumenti di capitale "
    "o offerte di azioni/obbligazioni, guidance, debiti, acquisizioni, cambi ai vertici). Ogni numero va copiato "
    "alla lettera come è scritto nel testo (stesse cifre e separatori, es. \"1,234.5\") e ripetuto in `numeri`. "
    "Non calcolare, non arrotondare, non convertire: un numero che non è nel testo non va scritto.\n"
    "- segnali_allarme: solo se il testo lo dice chiaramente; tipo fra going_concern (dubbi sulla continuità "
    "aziendale), restatement (bilanci passati da rifare), diluizione (nuove azioni, convertibili, offerte), "
    "taglio_guidance (previsioni ridotte); `citazione` è una frase copiata parola per parola dal testo.\n"
    "- impatto atteso sul prezzo dell'azione: positivo, negativo o neutro; `motivo` in una riga.\n"
    "- Un pezzo senza nulla di rilevante: fatti e segnali vuoti, impatto neutro.\n"
    "Rispondi solo con il JSON richiesto.")

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fatti": {"type": "array", "items": {
            "type": "object",
            "properties": {"testo": {"type": "string"}, "numeri": {"type": "array", "items": {"type": "string"}}},
            "required": ["testo", "numeri"]}},
        "segnali_allarme": {"type": "array", "items": {
            "type": "object",
            "properties": {"tipo": {"type": "string", "enum": list(ALLARMI)}, "citazione": {"type": "string"}},
            "required": ["tipo", "citazione"]}},
        "impatto": {"type": "string", "enum": list(IMPATTI)},
        "motivo": {"type": "string"},
    },
    "required": ["fatti", "segnali_allarme", "impatto", "motivo"],
}
SCHEMA_SINTESI: dict[str, Any] = {
    "type": "object",
    "properties": {"impatto": {"type": "string", "enum": list(IMPATTI)}, "motivo": {"type": "string"}},
    "required": ["impatto", "motivo"],
}
SYSTEM_SINTESI = (
    "Sei un analista. Ricevi i fatti chiave (già verificati) e i segnali d'allarme di un documento ufficiale di una "
    "società quotata. Dai l'impatto atteso sul prezzo dell'azione (positivo, negativo o neutro) e il motivo in una "
    "riga, in italiano. Rispondi solo con il JSON richiesto.")


@dataclass
class Fatto:
    testo: str
    numeri: list[str] = field(default_factory=list)


@dataclass
class Lettura:
    fatti: list[Fatto]
    allarmi: list[tuple[str, str]]  # (tipo, citazione)
    impatto: str
    motivo: str


def version_of(model: str) -> str:
    return f"{PROMPT_VERSION}|{model}"


def _intestazione(meta: dict[str, Any]) -> str:
    voci = ", ".join(meta.get("voci") or []) or "nessuna"
    return (f"Società: {meta.get('simbolo')}\nDocumento: {meta.get('tipo')} del {meta.get('data')} "
            f"({meta.get('titolo') or ''})\nVoci: {voci}")


def request_pezzo(model: str, meta: dict[str, Any], pezzo: str, i: int, n: int) -> dict[str, Any]:
    user = f"{_intestazione(meta)}\nPezzo {i} di {n}:\n\n{pezzo}"
    return {"model": model, "temperature": 0, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "scheda_documento",
                                                                       "schema": SCHEMA}}}


def _one_line(v: Any, cap: int) -> str:
    return " ".join(str(v or "").split())[:cap]


def _object(text: str) -> dict[str, Any]:
    raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("not an object")  # noqa: TRY004 - a bad answer, like a bad value
    return raw


def parse_pezzo(text: str) -> Lettura:
    """The reading of a piece; ValueError when the answer is not the JSON asked (bad single entries are skipped)."""
    raw = _object(text)
    fatti, allarmi, impatto = raw.get("fatti"), raw.get("segnali_allarme"), raw.get("impatto")
    if impatto not in IMPATTI or not isinstance(fatti, list) or not isinstance(allarmi, list):
        raise ValueError("impatto, fatti or segnali_allarme invalid")
    out_f = []
    for f in fatti:
        if not isinstance(f, dict) or not _one_line(f.get("testo"), FATTO_MAX):
            continue
        nums = f.get("numeri") if isinstance(f.get("numeri"), list) else []
        out_f.append(Fatto(_one_line(f["testo"], FATTO_MAX),
                           [str(x).strip() for x in nums if isinstance(x, (str, int, float)) and str(x).strip()]))
    out_a = [(a["tipo"], _one_line(a.get("citazione"), CITAZIONE_MAX)) for a in allarmi
             if isinstance(a, dict) and a.get("tipo") in ALLARMI]
    return Lettura(out_f, out_a, impatto, _one_line(raw.get("motivo"), MOTIVO_MAX))


def request_sintesi(model: str, meta: dict[str, Any], fatti: list[dict], allarmi: list[dict]) -> dict[str, Any]:
    lines = [f"- {f['testo']}" for f in fatti] or ["- nessun fatto verificato"]
    flags = ", ".join(a["tipo"] for a in allarmi) or "nessuno"
    user = f"{_intestazione(meta)}\nFatti chiave:\n" + "\n".join(lines) + f"\nSegnali d'allarme: {flags}"
    return {"model": model, "temperature": 0, "max_tokens": 300,
            "messages": [{"role": "system", "content": SYSTEM_SINTESI}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "sintesi_documento",
                                                                       "schema": SCHEMA_SINTESI}}}


def parse_sintesi(text: str) -> tuple[str, str]:
    raw = _object(text)
    if raw.get("impatto") not in IMPATTI:
        raise ValueError("impatto invalid")
    return raw["impatto"], _one_line(raw.get("motivo"), MOTIVO_MAX)


def _verified(f: Fatto, text: str) -> bool:
    nums = list(dict.fromkeys([*f.numeri, *testo.numeri(f.testo)]))
    return all(testo.numero_presente(n, text) for n in nums)


def fatti_verificati(letture: list[Lettura], text: str) -> tuple[list[dict], int]:
    """The facts whose numbers are all in `text` (normalized), deduplicated, at most MAX_FATTI; and how many were
    dropped for a number not found."""
    kept: dict[str, dict] = {}
    dropped = 0
    for r in letture:
        for f in r.fatti:
            if not _verified(f, text):
                dropped += 1
                continue
            kept.setdefault(f.testo.lower(), {"testo": f.testo, "numeri": f.numeri})
    return list(kept.values())[:MAX_FATTI], dropped


def allarmi(letture: list[Lettura], text: str, tipo: str, voci: list[str]) -> list[dict]:
    """The rules' red flags, then the model's whose quote is in the text; one per kind, in ALLARMI's order."""
    found = {a["tipo"]: a for a in testo.allarmi_regola(tipo, voci, text)}
    for r in letture:
        for kind, quote in r.allarmi:
            if kind not in found and testo.citazione_presente(quote, text):
                found[kind] = {"tipo": kind, "fonte": "modello", "citazione": quote}
    return [found[k] for k in ALLARMI if k in found]


def scheda(letture: list[Lettura], text: str, tipo: str, voci: list[str],
           sintesi: tuple[str, str] | None = None) -> dict[str, Any]:
    """The card of a document read in `letture` (one per piece); `text` normalized (`testo.normalizza`). The impact
    is the summary's when given, else the first piece's."""
    fatti, dropped = fatti_verificati(letture, text)
    impatto, motivo = sintesi or ((letture[0].impatto, letture[0].motivo) if letture else ("neutro", ""))
    return {"fatti_chiave": fatti, "fatti_scartati": dropped, "impatto": impatto, "motivo": motivo,
            "segnali_allarme": allarmi(letture, text, tipo, voci)}
