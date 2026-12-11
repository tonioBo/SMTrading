"""The summary card of a call (uso n. 8), in Italian, by the local model: guidance changes, key numbers, management's
tone, the analysts' main questions, risks.

A transcript longer than CHUNK_CHARS (~3 000 tokens, so that the smaller models fit) is read in pieces (`pezzi`,
on paragraph boundaries), each piece answered with the same JSON schema, then one more request merges the partial
cards (`body_sintesi`). Whatever the path, every number and guidance item is then checked in code against the WHOLE
transcript (`verifica`): `verificato` only when its citation is really in the transcript (case, punctuation and
spacing ignored, at least MIN_CITATION characters) and a number of the value is a number of the citation («3,2
miliardi» = «$3.2 billion»). Unverified items stay, marked false: the agents treat them as unreliable.

The card: {sintesi, guidance [{voce, prima, ora, direzione, citazione, verificata}], numeri [{voce, valore,
citazione, verificato}], tono {giudizio, perche}, domande_analisti [{tema, risposta_in_breve}], rischi [..],
numeri_verificati, numeri_totali, parti, modello}."""

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

CHUNK_CHARS = 12_000
MAX_TOKENS = 2000
MIN_CITATION = 15
DIREZIONI = ("alzata", "abbassata", "confermata", "nuova", "ritirata")
TONI = ("fiducioso", "neutro", "prudente", "difensivo")
MAX_ITEMS = 12
CAP = {"sintesi": 800, "voce": 120, "valore": 80, "citazione": 400, "perche": 600, "tema": 200, "risposta": 400,
       "rischio": 400, "prima": 80, "ora": 80}

SYSTEM = (
    "Sei un analista finanziario. Ricevi la trascrizione (di solito in inglese) di una conference call sui "
    "risultati di una società quotata. Rispondi SOLO con un oggetto JSON, testi in italiano, con queste chiavi:\n"
    '- "sintesi": 2-3 frasi;\n'
    '- "guidance": lista di {"voce", "prima", "ora", "direzione" (una di: alzata, abbassata, confermata, nuova, '
    'ritirata), "citazione"};\n'
    '- "numeri": lista dei numeri chiave {"voce", "valore", "citazione"};\n'
    '- "tono": {"giudizio" (uno di: fiducioso, neutro, prudente, difensivo), "perche"};\n'
    '- "domande_analisti": lista di {"tema", "risposta_in_breve"};\n'
    '- "rischi": lista di frasi brevi.\n'
    "Regole: «citazione» è la frase ESATTA della trascrizione, copiata parola per parola nella sua lingua, da cui "
    "prendi il numero o la guidance; non inventare numeri che non sono nella trascrizione; se un elemento manca, "
    "lista vuota. Non dare consigli di investimento."
)


def pezzi(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """The transcript in pieces of at most `size` characters, cut at paragraph boundaries when possible."""
    text = text.strip()
    if len(text) <= size:
        return [text]
    out: list[str] = []
    cur = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        while len(para) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(para[:size])
            para = para[size:]
        if not para:
            continue
        if cur and len(cur) + 2 + len(para) > size:
            out.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        out.append(cur)
    return out


def _body(model: str, user: str) -> dict[str, Any]:
    return {"model": model, "temperature": 0, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}


def body_pezzo(model: str, simbolo: str, testo: str, i: int, n: int) -> dict[str, Any]:
    where = f" (parte {i + 1} di {n}: considera solo questa parte)" if n > 1 else ""
    return _body(model, f"Società: {simbolo}. Trascrizione della conference call{where}:\n\n{testo}")


def body_sintesi(model: str, simbolo: str, parziali: list[dict[str, Any]]) -> dict[str, Any]:
    cards = json.dumps(parziali, ensure_ascii=False)
    return _body(model, f"Società: {simbolo}. Queste sono le schede parziali, una per parte della trascrizione. "
                        "Uniscile in una sola scheda con lo stesso schema: togli i doppioni, tieni le citazioni "
                        f"esatte, giudica il tono sull'insieme.\n\nSchede parziali:\n{cards}")


def leggi_json(text: str) -> dict[str, Any]:
    """The first JSON object in the answer (code fences and chatter ignored); ValueError when there is none."""
    start = text.find("{")
    while start != -1:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            start = text.find("{", start + 1)
            continue
        if isinstance(obj, dict):
            return obj
        start = text.find("{", start + 1)
    raise ValueError("nessun oggetto JSON nella risposta")


def _s(v: Any, cap: int) -> str | None:
    if v is None or isinstance(v, (dict, list)):
        return None
    s = " ".join(str(v).split())
    return s[:cap] if s else None


def _list(v: Any) -> list[Any]:
    return v[:MAX_ITEMS] if isinstance(v, list) else []


def normalizza(raw: dict[str, Any]) -> dict[str, Any]:
    """The model's card with the expected fields only, capped; items without their key field dropped."""
    guidance = []
    for g in _list(raw.get("guidance")):
        if not isinstance(g, dict) or not _s(g.get("voce"), CAP["voce"]):
            continue
        d = _s(g.get("direzione"), 20)
        guidance.append({"voce": _s(g.get("voce"), CAP["voce"]), "prima": _s(g.get("prima"), CAP["prima"]),
                         "ora": _s(g.get("ora"), CAP["ora"]),
                         "direzione": d.lower() if d and d.lower() in DIREZIONI else None,
                         "citazione": _s(g.get("citazione"), CAP["citazione"])})
    numeri = []
    for n in _list(raw.get("numeri")):
        if not isinstance(n, dict) or not _s(n.get("voce"), CAP["voce"]) or not _s(n.get("valore"), CAP["valore"]):
            continue
        numeri.append({"voce": _s(n.get("voce"), CAP["voce"]), "valore": _s(n.get("valore"), CAP["valore"]),
                       "citazione": _s(n.get("citazione"), CAP["citazione"])})
    tono = raw.get("tono") if isinstance(raw.get("tono"), dict) else {}
    giudizio = _s(tono.get("giudizio"), 20)
    domande = []
    for q in _list(raw.get("domande_analisti")):
        if isinstance(q, dict) and _s(q.get("tema"), CAP["tema"]):
            domande.append({"tema": _s(q.get("tema"), CAP["tema"]),
                            "risposta_in_breve": _s(q.get("risposta_in_breve"), CAP["risposta"])})
    rischi = [r for r in (_s(x, CAP["rischio"]) for x in _list(raw.get("rischi"))) if r]
    return {"sintesi": _s(raw.get("sintesi"), CAP["sintesi"]) or "", "guidance": guidance, "numeri": numeri,
            "tono": {"giudizio": giudizio.lower() if giudizio and giudizio.lower() in TONI else None,
                     "perche": _s(tono.get("perche"), CAP["perche"])},
            "domande_analisti": domande, "rischi": rischi}


_PLAIN = re.compile(r"[^0-9a-zà-ÿ%$€£]+")
_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _plain(text: str) -> str:
    return " ".join(_PLAIN.sub(" ", text.lower()).split())


def _values(token: str) -> set[float]:
    """The values a number may mean: «3,2» 3.2; «1,234» 1234 or 1.234; «1.234,5» 1234.5."""
    seps = [c for c in token if c in ".,"]
    if not seps:
        return {float(token)}
    if len(set(seps)) == 2:  # both: the last one is the decimal separator
        dec = token.rstrip("0123456789")[-1]
        thousands = "," if dec == "." else "."
        return {float(token.replace(thousands, "").replace(dec, "."))}
    sep = seps[0]
    groups = token.split(sep)
    out = set()
    if len(groups) == 2:
        out.add(float(token.replace(sep, ".")))
    if all(len(g) == 3 for g in groups[1:]):
        out.add(float(token.replace(sep, "")))
    return out


def _numbers(text: str) -> set[float]:
    out: set[float] = set()
    for t in _NUM.findall(text or ""):
        out |= {round(v, 9) for v in _values(t)}
    return out


def stesso_numero(valore: str, citazione: str) -> bool:
    """A number of `valore` is a number of `citazione`."""
    return bool(_numbers(valore) & _numbers(citazione))


def _in(citazione: str | None, transcript_plain: str) -> bool:
    c = _plain(citazione or "")
    return len(c) >= MIN_CITATION and c in transcript_plain


def verifica(card: dict[str, Any], transcript: str) -> dict[str, Any]:
    """The card with `verificato` on each number and `verificata` on each guidance item, and the counts."""
    plain = _plain(transcript)
    numeri = [{**n, "verificato": _in(n.get("citazione"), plain) and stesso_numero(n["valore"], n["citazione"])}
              for n in card.get("numeri", [])]
    guidance = [{**g, "verificata": _in(g.get("citazione"), plain)} for g in card.get("guidance", [])]
    return {**card, "numeri": numeri, "guidance": guidance,
            "numeri_verificati": sum(1 for n in numeri if n["verificato"]), "numeri_totali": len(numeri)}


Chat = Callable[[dict[str, Any]], Awaitable[str]]


async def riassumi(chat: Chat, model: str, simbolo: str, transcript: str, *,
                   size: int = CHUNK_CHARS) -> dict[str, Any]:
    """The verified card; ValueError when an answer is not a JSON object, the chat's own errors pass through."""
    parts = pezzi(transcript, size)
    partial = [normalizza(leggi_json(await chat(body_pezzo(model, simbolo, p, i, len(parts)))))
               for i, p in enumerate(parts)]
    card = partial[0] if len(partial) == 1 else normalizza(leggi_json(await chat(body_sintesi(model, simbolo,
                                                                                               partial))))
    return {**verifica(card, transcript), "parti": len(parts), "modello": model}
