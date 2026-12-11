"""The deterministic checks of the «banco di prova»: the same input always gives the same score, no model judges
another. Numbers are read in both notations (12.4 and 12,4; 1.250 and 1,250 may be thousands), strings compared
without case, accents and outer punctuation, an expected string may list alternatives («CEO|amministratore
delegato») and is found when contained in the answer."""

import json
import math
import re
import unicodedata
from typing import Any

_FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")
_NUM = re.compile(r"\d+(?:[.,]\d+)*")
_TICKER = re.compile(r"\b[A-Z][A-Z0-9]{0,5}(?:\.[A-Z]{1,3})?\b")
_WORD = re.compile(r"[a-zàèéìòùáíóú']+")


def _insieme(parole: str) -> frozenset[str]:
    return frozenset(parole.split())


_IT = _insieme(
    "il lo la i gli le un una uno di del dello della dei degli delle al allo alla ai agli alle dal dalla dai dalle "
    "nel nella nei nelle sul sulla sui sulle che è e ed per con da non più sono ha hanno anche come dopo tra fra "
    "questo questa si se ma o ad quanto secondo oltre verso sotto sopra mentre perché già ancora essere stato "
    "stata stati sua suo suoi sue loro cui dell all nell sull l un' quale quali molto poco ogni tutti tutto "
    "presso circa contro senza rispetto")
_EN = _insieme(
    "the of and to is are was were has have had after with for from by on at as its their which that this than "
    "be been will would said says shares stock rose fell up down new over amid into it an or but not more")
_TRUE = {"true", "si", "sì", "vero", "yes", "1"}
_FALSE = {"false", "no", "falso", "0"}
_NONE = {"", "null", "none", "n.d.", "n.d", "nd", "n/a", "na", "nessuno", "nessuna", "-", "—"}
TOLLERANZA = 0.005  # relative, for numbers


def leggi_json(text: Any) -> dict[str, Any] | None:
    """The JSON object of an answer (also inside ``` fences or after a sentence); None when there is none."""
    if not isinstance(text, str):
        return None
    t = _FENCE.sub("", text.strip())
    for candidate in (t, t[t.find("{"):t.rfind("}") + 1] if "{" in t else ""):
        try:
            raw = json.loads(candidate)
        except ValueError:
            continue
        return raw if isinstance(raw, dict) else None
    return None


def letture(token: str) -> set[float]:
    """Every value a written number may mean: «12,4» 12.4; «1.250» 1.25 or 1250; «1.250,5» 1250.5."""
    seps = [c for c in token if c in ".,"]
    if not seps:
        return {float(token)}
    if len(set(seps)) == 2:
        dec = seps[-1]
        th = "," if dec == "." else "."
        return {float(token.replace(th, "").replace(dec, "."))}
    sep = seps[0]
    groups = token.split(sep)
    out = set()
    if len(groups) == 2:
        out.add(float(token.replace(sep, ".")))
    if all(len(g) == 3 for g in groups[1:]):
        out.add(float(token.replace(sep, "")))
    if not out:
        out.add(float(token.replace(sep, "")))
    return out


def numeri(text: str) -> list[str]:
    return _NUM.findall(text or "")


def _vicino(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def numeri_inventati(uscita: str, ingresso: str) -> list[str]:
    """The numbers of `uscita` that are nowhere in `ingresso` (in either notation)."""
    known = set().union(*(letture(t) for t in numeri(ingresso))) if numeri(ingresso) else set()
    out = []
    for tok in numeri(uscita):
        if not any(_vicino(v, k) for v in letture(tok) for k in known) and tok not in out:
            out.append(tok)
    return out


def numeri_persi(ingresso: str, uscita: str) -> list[str]:
    """The numbers of `ingresso` missing from `uscita` (a translation must keep them)."""
    return numeri_inventati(ingresso, uscita)


def ticker_estranei(testo: str, simboli_uscita: list[Any], consentiti: set[str], universo: set[str]) -> list[str]:
    """Tickers the answer names that are not among `consentiti`: those it lists, and those of `universo` (every
    ticker of the sample) written in its text."""
    out: list[str] = []
    for s in simboli_uscita or []:
        s = str(s).strip().upper()
        if s and s not in consentiti and s not in out:
            out.append(s)
    for tok in _TICKER.findall(testo or ""):
        if tok in universo and tok not in consentiti and tok not in out:
            out.append(tok)
    return out


def _parole_it_en(text: str) -> tuple[int, int]:
    words = _WORD.findall((text or "").lower())
    return sum(1 for w in words if w in _IT), sum(1 for w in words if w in _EN)


def italiano(text: str) -> bool:
    it, en = _parole_it_en(text)
    return it >= 2 and it > en


def senza_italiano(text: str) -> bool:
    """No Italian function word at all (a headline to translate)."""
    return _parole_it_en(text)[0] == 0


def parole(text: str) -> int:
    return len((text or "").split())


def norma(s: Any) -> str:
    t = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().casefold()
    return " ".join(t.split()).strip(" .,:;!?\"'()[]")


def _numero_di(v: Any) -> set[float] | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float):
        return {float(v)}
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:[.,]\d+)*", v)
        if m:
            sign = -1.0 if m.group(0).startswith("-") else 1.0
            return {sign * x for x in letture(m.group(0).lstrip("-"))}
    return None


def uguale(atteso: Any, ottenuto: Any) -> bool:
    """One field: numbers within TOLLERANZA, booleans exact, strings by `norma` (contained, alternatives with «|»),
    None matched by an empty answer («null», «n.d.»…)."""
    if atteso is None:
        return ottenuto is None or (isinstance(ottenuto, str) and norma(ottenuto) in _NONE) or ottenuto == []
    if ottenuto is None:
        return False
    if isinstance(atteso, bool):
        if isinstance(ottenuto, bool):
            return atteso is ottenuto
        n = norma(ottenuto)
        return n in (_TRUE if atteso else _FALSE)
    if isinstance(atteso, int | float):
        got = _numero_di(ottenuto)
        return bool(got) and any(math.isclose(float(atteso), g, rel_tol=TOLLERANZA, abs_tol=1e-9) for g in got)
    got = norma(ottenuto)
    return any(a and (a == got or a in got) for a in (norma(x) for x in str(atteso).split("|")))


def f1_insiemi(atteso: list[Any], ottenuto: Any) -> float:
    """F1 (0–1) of two lists, items matched with `uguale`."""
    got = [x for x in ottenuto if x not in (None, "")] if isinstance(ottenuto, list) else []
    if not atteso and not got:
        return 1.0
    if not atteso or not got:
        return 0.0
    used: set[int] = set()
    tp = 0
    for a in atteso:
        for i, g in enumerate(got):
            if i not in used and (uguale(a, g) or uguale(g, a)):
                used.add(i)
                tp += 1
                break
    if tp == 0:
        return 0.0
    p, r = tp / len(got), tp / len(atteso)
    return 2 * p * r / (p + r)


def estrazione(atteso: dict[str, Any], ottenuto: dict[str, Any] | None) -> float:
    """0–100: the share of expected fields answered right (a list field counts its F1)."""
    if not isinstance(ottenuto, dict) or not atteso:
        return 0.0
    tot = 0.0
    for k, a in atteso.items():
        g = ottenuto.get(k)
        tot += f1_insiemi(a, g) if isinstance(a, list) else float(uguale(a, g))
    return 100 * tot / len(atteso)


def prec_rec(coppie: list[tuple[bool, bool]]) -> dict[str, Any]:
    """(expected, predicted) pairs → precision, recall, F1 in %; nothing to find and nothing found is 100."""
    tp = sum(1 for a, p in coppie if a and p)
    fp = sum(1 for a, p in coppie if not a and p)
    fn = sum(1 for a, p in coppie if a and not p)
    if tp + fp + fn == 0:
        prec = rec = f1 = 100.0
    else:
        prec = 100 * tp / (tp + fp) if tp + fp else 0.0
        rec = 100 * tp / (tp + fn) if tp + fn else 100.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"precisione": round(prec, 1), "richiamo": round(rec, 1), "f1": round(f1, 1), "veri_positivi": tp,
            "su": len(coppie)}


def _parole_wer(text: str) -> list[str]:
    return re.findall(r"\w+", (text or "").casefold())


def wer(riferimento: str, ipotesi: str) -> float:
    """Word error rate (0–1+): edits to turn the transcription into the reference, over its words."""
    ref, hyp = _parole_wer(riferimento), _parole_wer(ipotesi)
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def mae(reali: list[float], previsti: list[float]) -> float:
    return sum(abs(a - b) for a, b in zip(reali, previsti, strict=True)) / len(reali)


def recall_at_k(ordinati: list[str], rilevanti: set[str], k: int) -> float:
    if not rilevanti:
        return 1.0
    return len(set(ordinati[:k]) & rilevanti) / len(rilevanti)


def termini(text: str, richiesti: list[str]) -> float:
    """0–1: the share of required terms present (each may list alternatives with «|»), case and accents ignored."""
    if not richiesti:
        return 1.0
    t = norma(text)
    return sum(1 for r in richiesti if any(norma(x) in t for x in r.split("|"))) / len(richiesti)
