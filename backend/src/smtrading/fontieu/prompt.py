"""The question to the local model for one European news item (pure): translate the headline and the summary into
Italian, name the titles of interest it is about. The answer's symbols are only proposals: `verifica` keeps those in
the list given and cited in the original text (`newsllm.rules.cited`; an Italian text: `nomi_it.citato`)."""

import json
import re
from dataclasses import dataclass
from typing import Any

from smtrading.fontieu import nomi_it
from smtrading.newsllm import rules

PROMPT_VERSION = "eu-1"
MAX_TOKENS = 600
TITLE_MAX = 400
SUMMARY_MAX = 1200
MAX_SYMBOLS = 5

SYSTEM = """Sei un traduttore finanziario. Ricevi UNA notizia di una fonte europea, nella sua lingua originale, e
l'elenco dei titoli che ci interessano. Rispondi SOLO con JSON compatto:
- titolo_it: il titolo tradotto in italiano, fedele, senza aggiunte né commenti. Se è già in italiano, ricopialo.
- sommario_it: il sommario tradotto in italiano (al più 3 frasi), null se non c'è sommario.
- simboli: i simboli dell'elenco di cui la notizia parla esplicitamente (nome della società o ticker nel testo).
  Lista vuota se nessuno. Mai simboli fuori dall'elenco, mai dedotti da settore o paese.
Non dare giudizi né consigli: traduci e collega soltanto."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"titolo_it": {"type": "string"}, "sommario_it": {"type": ["string", "null"]},
                   "simboli": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_SYMBOLS}},
    "required": ["titolo_it", "sommario_it", "simboli"],
}


@dataclass(frozen=True)
class Risposta:
    titolo_it: str
    sommario_it: str | None
    simboli: list[str]


def _user(title: str, summary: str | None, lingua: str | None, candidati: dict[str, str]) -> str:
    elenco = "\n".join(f"- {s} — {n}" for s, n in candidati.items()) or "- (nessuno)"
    return (f"Lingua: {lingua or 'sconosciuta'}\nTitolo: {title}\nSommario: {summary or '(nessuno)'}\n"
            f"Titoli che ci interessano:\n{elenco}")


def request_body(model: str, title: str, summary: str | None, lingua: str | None,
                 candidati: dict[str, str]) -> dict[str, Any]:
    return {"model": model, "temperature": 0, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": _user(title, summary, lingua, candidati)}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "traduzione", "schema": SCHEMA}}}


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def parse_answer(text: str) -> Risposta:
    """The answer; ValueError when it is not the JSON asked for (or the headline is empty)."""
    raw = json.loads(_FENCE.sub("", (text or "").strip()))
    if not isinstance(raw, dict):
        raise ValueError("non è un oggetto")  # noqa: TRY004 - a bad answer, like a bad value
    titolo = " ".join(str(raw.get("titolo_it") or "").split())[:TITLE_MAX]
    if not titolo:
        raise ValueError("titolo_it vuoto")
    som = raw.get("sommario_it")
    sommario = " ".join(som.split())[:SUMMARY_MAX] or None if isinstance(som, str) else None
    syms = raw.get("simboli")
    simboli = [str(s).strip().upper()[:32] for s in syms if str(s).strip()][:MAX_SYMBOLS] \
        if isinstance(syms, list) else []
    return Risposta(titolo, sommario, simboli)


def verifica(proposti: list[str], title: str, summary: str | None, candidati: dict[str, str],
             lingua: str | None = None) -> list[str]:
    """The proposed symbols that are in `candidati` and cited in the original headline or summary."""
    testo = f"{title}\n{summary or ''}"
    cita = nomi_it.citato if lingua == "it" else rules.cited
    return sorted({s for s in proposti if s in candidati and cita(testo, s, candidati[s])})
