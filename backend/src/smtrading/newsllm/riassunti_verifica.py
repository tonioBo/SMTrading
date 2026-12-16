"""The checks on the local model's digest (uso 4, spec 2026-12-11-riassunti-agenti): pure functions, no I/O.

`verify(answer, inputs, refs)` reads the model's JSON {testo, punti: [{fatto, fonti}], tono} and returns it cleaned,
or (None, why) when:
- it is not that JSON (a code fence around it is fine), the text is empty or far too long, too many points, a point
  without sources, a `tono` outside TONI;
- a source it cites (`n3`, `e1`, in `fonti` or in the text) is not one of `refs`;
- a number of the text or of a point is not in the inputs (same value, with a comma or a dot as the decimal mark,
  with or without thousands separators, sign ignored): the model copies numbers, it never computes or invents them;
- a word all in capitals (a ticker such as AAPL or ENI.MI, an acronym) is neither in the inputs nor in ACRONIMI;
- the text or a point holds a Chinese, Japanese or Korean character (E9, `prompt.has_cjk`: «Un漏洞 su Coinbase»)."""

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from smtrading.newsllm.prompt import has_cjk

TONI = ("positivo", "negativo", "misto", "neutro")
MAX_TESTO = 600  # what the prompt asks
MAX_TESTO_HARD = 2 * MAX_TESTO  # beyond this the answer is dropped
MAX_PUNTI = 5
MAX_FATTO = 300
ACRONIMI = frozenset({
    "USA", "UE", "EU", "UK", "BCE", "ECB", "FED", "BOE", "BOJ", "CEO", "CFO", "COO", "CDA", "IPO", "OPA", "OPS", "PIL",
    "GDP", "ETF", "ETC", "EPS", "SEC", "FDA", "EMA", "AI", "IA", "CPI", "PMI", "NYSE", "NASDAQ", "EUR", "USD", "GBP",
    "CHF", "JPY", "Q1", "Q2", "Q3", "Q4", "H1", "H2", "FY", "ESG", "M&A", "OK",
})

_NUM = re.compile(r"(?<![\w])\d+(?:[.,]\d+)*")
_CAPS = re.compile(r"(?<![\w.])[A-Z][A-Z0-9]{1,5}(?:\.[A-Z]{1,3})?(?![\w])")
_REF = re.compile(r"(?<![\w])[ne]\d+(?![\w])")


def numbers(text: str) -> list[str]:
    """The numbers written in `text` (sign dropped; `n1`, `Q4`, `1g` style tokens glued to a letter are not numbers
    when the letter comes first)."""
    return _NUM.findall(text or "")


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s).normalize()
    except InvalidOperation:
        return None


def values(token: str) -> set[Decimal]:
    """Every value `token` may mean: «1.500» is 1500 or 1.5, «1.500,5» is 1500.5, «14,235» is 14.235 or 14235."""
    out: set[Decimal | None] = set()
    has_dot, has_comma = "." in token, "," in token
    if has_dot and has_comma:
        dec_sep = "," if token.rfind(",") > token.rfind(".") else "."
        th_sep = "." if dec_sep == "," else ","
        out.add(_dec(token.replace(th_sep, "").replace(dec_sep, ".")))
    elif has_dot or has_comma:
        sep = "." if has_dot else ","
        out.add(_dec(token.replace(sep, "")))  # thousands
        if token.count(sep) == 1:
            out.add(_dec(token.replace(sep, ".")))  # decimal mark
    else:
        out.add(_dec(token))
    return {v for v in out if v is not None}


def input_values(inputs: str) -> set[Decimal]:
    out: set[Decimal] = set()
    for t in numbers(inputs):
        out |= values(t)
    return out


def input_words(inputs: str) -> set[str]:
    out: set[str] = set()
    for w in _CAPS.findall(inputs or ""):
        out.add(w)
        out.add(w.split(".", 1)[0])
    return out


def _parse(answer: str) -> dict[str, Any] | None:
    text = (answer or "").strip()
    if "{" not in text or "}" not in text:
        return None
    try:
        out = json.loads(text[text.index("{"): text.rindex("}") + 1])
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def verify(answer: str, inputs: str, refs: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    """(the cleaned digest {testo, punti, tono}, None) or (None, why it was dropped)."""
    raw = _parse(answer)
    if raw is None:
        return None, "risposta non in JSON"
    testo = raw.get("testo")
    if not isinstance(testo, str) or not testo.strip():
        return None, "testo vuoto"
    testo = " ".join(testo.split())
    if len(testo) > MAX_TESTO_HARD:
        return None, f"testo troppo lungo ({len(testo)} caratteri)"
    tono = raw.get("tono")
    if tono not in TONI:
        return None, f"tono non valido: {str(tono)[:20]}"
    punti_raw = raw.get("punti")
    if punti_raw is None:
        punti_raw = []
    if not isinstance(punti_raw, list) or len(punti_raw) > MAX_PUNTI:
        return None, "punti non validi o troppi"
    punti: list[dict[str, Any]] = []
    for p in punti_raw:
        if not isinstance(p, dict) or not isinstance(p.get("fatto"), str) or not p["fatto"].strip():
            return None, "punto senza fatto"
        fonti = p.get("fonti")
        if not isinstance(fonti, list) or not fonti or not all(isinstance(f, str) for f in fonti):
            return None, "punto senza fonti"
        fatto = " ".join(p["fatto"].split())[:MAX_FATTO]
        punti.append({"fatto": fatto, "fonti": [f.strip() for f in fonti]})
    if has_cjk(testo) or any(has_cjk(p["fatto"]) for p in punti):
        return None, "caratteri cinesi o giapponesi nel testo"
    cited = {f for p in punti for f in p["fonti"]} | set(_REF.findall(testo))
    unknown = sorted(cited - refs)
    if unknown:
        return None, f"fonte inesistente: {', '.join(unknown)}"
    written = " ".join([testo, *(p["fatto"] for p in punti)])
    known = input_values(inputs)
    for tok in numbers(written):
        if not values(tok) & known:
            return None, f"numero non presente negli input: {tok}"
    words = input_words(inputs) | ACRONIMI
    for w in _CAPS.findall(written):
        if w not in words:
            return None, f"simbolo o sigla non presente negli input: {w}"
    return {"testo": testo, "punti": punti, "tono": tono}, None


__all__ = ["ACRONIMI", "MAX_PUNTI", "MAX_TESTO", "TONI", "input_values", "input_words", "numbers", "values", "verify"]
