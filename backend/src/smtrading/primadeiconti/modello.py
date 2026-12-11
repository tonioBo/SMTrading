"""The local model's part of a «prima dei conti» card, and the card's text.

The model gets the facts as text (`fatti_testo`, every number written by SMTrading; no portfolio data: positions, stops,
targets, entry orders and watchlists stay out, owner decision of 11/12, so one card per symbol can go to every agent
and only the code adds, at read time, each agent's own positions) and answers JSON {notizie,
documenti, rischi: [..]} in Italian: what the recent news and documents say, the main risks into the report. Checked
here (`verifica`), field by field (each risk on its own):
- every number it writes must be among the numbers of the facts it was given (`numeri`: decimal comma or point, sign
  and % ignored); a field with another number is dropped;
- a sentence that reads like an order or a recommendation (`sembra_ordine`: «compra», «vendi», «chiudi la
  posizione», «alleggerisci», «conviene»…) is dropped: the card informs, it never tells what to do.
At most TENTATIVI requests, the second with the reasons of the drops; then the facts alone, the outcome written on the
card. An unreachable model (`LlmUnavailable`) is the caller's to handle."""

import json
import re
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from smtrading.primadeiconti.fatti import NEWS_DAYS, dec, importo, numero, pct
from smtrading.telegram.render import utf16_len

TENTATIVI = 2
MAX_TOKENS = 900
TEMPERATURE = (0.2, 0.1)
MAX_RISCHI = 4
CAMPO_MAX = 700
TESTO_MAX = 3800
TITOLO_MAX = 160
NEWS_IN_TEXT = 5
DOCS_IN_TEXT = 3
FOOTER = "Informazione, non un ordine."
HEAD = "📅 PRIMA DEI CONTI"
GIORNI = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")

SISTEMA = (
    "Sei un analista che prepara una scheda informativa in italiano per chi segue un titolo il giorno prima della "
    "pubblicazione dei risultati trimestrali. Usa SOLO i fatti che ti vengono dati: non aggiungere notizie, cifre, "
    "stime o date che non ci sono. Se scrivi un numero, deve essere identico a uno dei fatti. Non dare consigli e non "
    "dare ordini: non dire di comprare, vendere, chiudere, ridurre o aumentare posizioni, né di spostare stop o "
    "obiettivi. Descrivi, non decidere. Frasi brevi e chiare, niente markdown, niente emoji.")

_SCHEMA = {
    "type": "object",
    "properties": {
        "notizie": {"type": "string", "description": "cosa dicono le notizie recenti, 1-3 frasi (vuoto se nessuna)"},
        "documenti": {"type": "string", "description": "cosa dicono i documenti recenti, 1-2 frasi (vuoto se nessuno)"},
        "rischi": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_RISCHI,
                   "description": "i rischi principali verso i conti, una frase ciascuno"},
    },
    "required": ["notizie", "documenti", "rischi"],
    "additionalProperties": False,
}

_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_ORDINE = re.compile(
    r"\b(?:compra(?:re|te)?|compri|acquista(?:re|te)?|acquisti|vend(?:i|ere|ete|a)|"
    r"chiud(?:i|ere|ete)\s+(?:la|le)\s+posizion\w*|alleggeri(?:sci|re|te)|riduci|ridurre\s+la\s+posizione|"
    r"aument(?:a|are)\s+la\s+posizione|conviene|consiglio\s+di|consigliamo|suggerisco|suggeriamo|raccomand\w*|"
    r"meglio\s+(?:comprare|vendere|chiudere|uscire|entrare)|entra(?:re)?\s+in\s+posizione|"
    r"esc(?:i|ire)\s+dalla\s+posizione|sposta(?:re)?\s+lo\s+stop|metti(?:ere)?\s+lo\s+stop)\b",
    re.IGNORECASE)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def numeri(text: str) -> set[str]:
    """The numbers of a text, normalized («1,60» → «1.6», «2026» → «2026»)."""
    out = set()
    for tok in _NUM.findall(text or ""):
        try:
            out.add(_strip(format(Decimal(tok.replace(",", ".")), "f")))
        except InvalidOperation:  # «1.234.567»: kept as written
            out.add(tok)
    return out


def _strip(s: str) -> str:
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def sembra_ordine(text: str) -> bool:
    return bool(_ORDINE.search(text or ""))


def _check(text: Any, allowed: set[str], label: str, scarti: list[str]) -> str | None:
    if not isinstance(text, str) or not text.strip():
        return None
    t = " ".join(text.split())[:CAMPO_MAX]
    if sembra_ordine(t):
        scarti.append(f"{label}: sembra un ordine o un consiglio, scrivi solo informazioni")
        return None
    extra = sorted(numeri(t) - allowed)
    if extra:
        scarti.append(f"{label}: numero {', '.join(extra)} non presente nei fatti")
        return None
    return t


def verifica(sintesi: Any, allowed: set[str]) -> tuple[dict[str, Any] | None, list[str]]:
    """(the summary with the failing fields dropped, the reasons); None when it is not the expected object."""
    if not isinstance(sintesi, dict):
        return None, ["la risposta non è l'oggetto JSON richiesto"]
    scarti: list[str] = []
    rischi_in = sintesi.get("rischi")
    rischi = []
    for i, r in enumerate(rischi_in if isinstance(rischi_in, list) else []):
        ok = _check(r, allowed, f"rischio {i + 1}", scarti)
        if ok:
            rischi.append(ok)
    return {"notizie": _check(sintesi.get("notizie"), allowed, "notizie", scarti),
            "documenti": _check(sintesi.get("documenti"), allowed, "documenti", scarti),
            "rischi": rischi[:MAX_RISCHI]}, scarti


def _content(s: dict[str, Any] | None) -> int:
    if not s:
        return 0
    return int(bool(s.get("notizie"))) + int(bool(s.get("documenti"))) + len(s.get("rischi") or [])


def body(model: str, facts: str, scarti: list[str] | None = None, attempt: int = 0) -> dict[str, Any]:
    prompt = ("Ecco i fatti sul titolo che domani (o al prossimo giorno di borsa) pubblica i risultati.\n\n" + facts
              + "\n\nScrivi in JSON: «notizie» (cosa dicono le notizie recenti), «documenti» (cosa dicono i documenti "
                "recenti) e «rischi» (al massimo quattro rischi principali verso i conti, una frase ciascuno). Usa "
                "solo numeri presenti nei fatti.")
    if scarti:
        prompt += ("\n\nNella risposta precedente alcune parti sono state scartate; riscrivile correggendo:\n"
                   + "\n".join(f"- {s}" for s in scarti))
    return {"model": model, "temperature": TEMPERATURE[min(attempt, len(TEMPERATURE) - 1)], "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SISTEMA}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "scheda", "schema": _SCHEMA}}}


def _parse(text: str) -> Any:
    try:
        return json.loads(_FENCE.sub("", (text or "").strip()))
    except ValueError:
        return None


async def sintetizza(chat: Callable[[dict[str, Any]], Awaitable[tuple[str, float]]], model: str,
                     facts: str) -> tuple[dict[str, Any] | None, str]:
    """(the checked summary or None, the outcome: «ok» | «scartata: …»). LlmUnavailable propagates."""
    allowed = numeri(facts)
    best: dict[str, Any] | None = None
    scarti: list[str] = []
    for attempt in range(TENTATIVI):
        text, _ = await chat(body(model, facts, scarti, attempt))
        out, scarti = verifica(_parse(text), allowed)
        if _content(out) > _content(best):
            best = out
        if not scarti and _content(out):
            return out, "ok"
    if _content(best):
        return best, "ok"
    return None, "scartata: " + ("; ".join(scarti) if scarti else "risposta vuota")[:300]


# --- the text ----------------------------------------------------------------------------------------------------

def _giorno(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{GIORNI[d.weekday()]} {d:%d/%m}"


def _dm(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%d/%m") if iso else "?"


def _n(v: Any) -> str | None:
    return numero(dec(v))


def _position_line(p: dict[str, Any], symbol: str) -> str:
    parts = [f"{p['portafoglio']} · {_n(p.get('qty'))} {symbol}"]
    if p.get("risultato_pct") is not None:
        parts[0] += f", {pct(p['risultato_pct'])}"
    for key, dist, label in (("stop", "distanza_stop_pct", "stop"),
                             ("obiettivo", "distanza_obiettivo_pct", "obiettivo")):
        if p.get(key) is not None:
            far = f" ({pct(p[dist])})" if p.get(dist) is not None else ""
            parts.append(f"{label} {_n(p[key])}{far}")
        else:
            parts.append(f"nessun {label}")
    return " · ".join(parts)


def _facts_lines(s: dict[str, Any], *, full: bool, portafogli: bool = True) -> list[str]:
    sym = s["symbol"]
    lines = []
    if s.get("nome"):
        lines.append(f"{sym}: {s['nome']}")
    if portafogli:
        for p in s.get("posizioni") or []:
            lines.append("In posizione: " + _position_line(p, sym))
        for w in s.get("osservazione") or []:
            lines.append(f"In osservazione: {w['portafoglio']} · {w['motivo']}")
        names = list(dict.fromkeys(w["lista"] for w in s.get("liste") or [] if w.get("lista")))
        if names:
            lines.append("In lista d'osservazione: " + ", ".join(names))
    c = s.get("consenso") or {}
    if c:
        bits = []
        if c.get("eps_stimato") is not None:
            bits.append(f"EPS {_n(c['eps_stimato'])}")
        if c.get("ricavi_stimati") is not None:
            bits.append(f"ricavi {importo(dec(c['ricavi_stimati']))}")
        lines.append("Consenso: " + " · ".join(bits))
    else:
        lines.append("Consenso: non disponibile nei nostri dati")
    sp = s.get("sorprese") or []
    if sp:
        lines.append("Ultime sorprese (EPS effettivo contro stimato): " + "; ".join(
            f"{_dm(x['data'])} {_n(x['eps_effettivo'])} contro {_n(x['eps_stimato'])}"
            + (f" ({pct(x['sorpresa_pct'])})" if x.get("sorpresa_pct") is not None else "") for x in sp))
    news = s.get("notizie") or []
    gravi = sum(1 for n in news if n.get("grave"))
    lines.append(f"Notizie degli ultimi {NEWS_DAYS} giorni: {len(news)}" + (f" ({gravi} gravi)" if gravi else ""))
    for n in news if full else news[:NEWS_IN_TEXT]:
        title = n["titolo"] if full else n["titolo"][:TITOLO_MAX]
        extra = ""
        if full:
            extra = "".join(f" · {v}" for v in (n.get("tipo"), n.get("direzione"),
                                                "grave" if n.get("grave") else None, n.get("motivo")) if v)
        lines.append(f"– {title} ({_dm(n.get('data'))}){extra}")
    docs = s.get("documenti") or []
    if docs:
        lines.append(f"Documenti recenti: {len(docs)}")
        for d in docs if full else docs[:DOCS_IN_TEXT]:
            kind = f"{d['tipo']} · " if d.get("tipo") and d["tipo"] != d.get("titolo") else ""
            summary = f": {d['sintesi']}" if full and d.get("sintesi") else ""
            lines.append(f"– {kind}{d['titolo'][:TITOLO_MAX]} ({_dm(d.get('data'))}){summary}")
    return lines


def fatti_testo(s: dict[str, Any]) -> str:
    """The facts the model reads: titles in full, no portfolio data (positions, stops, targets, entry orders,
    watchlists), so no number of the summary can be a portfolio's."""
    when = f"Risultati: {_giorno(s['data_conti'])}" + (f", {s['ora']}" if s.get("ora") else "")
    return "\n".join([when, *_facts_lines(s, full=True, portafogli=False)])


def testo(s: dict[str, Any]) -> str:
    """The card's text (Telegram, the MCP answer), at most TESTO_MAX UTF-16 units."""
    head = f"{HEAD} · {s['symbol']} · {_giorno(s['data_conti'])}" + (f", {s['ora']}" if s.get("ora") else "")
    body_lines = _facts_lines(s, full=False)
    sn = s.get("sintesi")
    tail: list[str] = []
    if sn:
        if sn.get("notizie"):
            tail.append(f"Notizie in breve: {sn['notizie']}")
        if sn.get("documenti"):
            tail.append(f"Documenti in breve: {sn['documenti']}")
        if sn.get("rischi"):
            tail.append("Rischi verso i conti:")
            tail.extend(f"• {r}" for r in sn["rischi"])
        tail.append(f"Sintesi del modello locale ({s.get('modello') or '?'}): numeri controllati sulle fonti, "
                    "il resto è l'opinione del modello.")
    else:
        tail.append(f"Sintesi del modello non disponibile: {s.get('sintesi_esito') or 'non preparata'}")
    tail.append(FOOTER)
    lines = [head, *body_lines, *tail]
    while utf16_len("\n".join(lines)) > TESTO_MAX and len(body_lines) > 1:
        body_lines.pop()
        lines = [head, *body_lines, "…", *tail]
    text = "\n".join(lines)
    if utf16_len(text) > TESTO_MAX:  # a summary longer than everything: cut it
        text = text[: TESTO_MAX - len(FOOTER) - 3] + "…\n" + FOOTER
    return text
