"""The local model's two pieces of the podcast (Qwen on the home PC, `newsllm.client.LocalLlm.chat`; llama-swap
queues it after any classification in progress): `in_breve`, two or three warm sentences opening the episode, and
`notizie`, the day's news (titles often in English) told in Italian as a podcast host would.

The model never writes a number: every figure of the episode comes from SMTrading's templates (`copione`). An answer
keeps only its sentences without digits or number words of a figure («per cento», «virgola», «miliardi»…), list
markers, markdown and the model's thinking removed, and is accepted only as Italian prose of the expected length;
otherwise the model is asked once more, then that piece falls back to the template. The model switched off (`modello` off on «Elaborazioni GPU»), unreachable or slow: the templates
alone, the episode still goes out."""

import dataclasses
import json
import logging
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.newsllm.settings import CONNECTOR
from smtrading.podcast.copione import DIREZIONI_PARLATE, TIPI_PARLATI, Fatti

log = logging.getLogger(__name__)

MAX_NOTIZIE = 6
LIMITI = {"in_breve": (60, 450), "notizie": (150, 1800)}
MAX_TOKENS = {"in_breve": 220, "notizie": 700}
TIMEOUT_S = 150.0
TENTATIVI = 2

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_VIETATE = re.compile(
    r"\d|per ?cento|percent|virgola|milion|miliard|\bmila\b|dollar|euro\b|\$|€|%|https?:|\*\*|#|^\s*[-•*]\s",
    re.IGNORECASE | re.MULTILINE)
_ITALIANE = {"il", "la", "di", "che", "e", "per", "un", "una", "del", "della", "con", "sono", "è", "oggi", "le", "i"}

SISTEMA = (
    "Sei la conduttrice di un podcast finanziario italiano di fine giornata, voce calda e chiara. Scrivi SOLO testo "
    "da leggere ad alta voce, in italiano corretto e naturale, frasi brevi. Regole assolute: non scrivere MAI cifre, "
    "numeri, percentuali, prezzi, importi o date (i numeri li legge un altro segmento); non inventare fatti che non "
    "sono nei dati; niente elenchi, niente titoli, niente markdown, niente emoji, niente saluti finali; non dare "
    "consigli d'investimento.")


def _prompt_in_breve(f: Fatti) -> str:
    ed = f.edizione
    indici = [f"{i.nome}: {'in rialzo' if i.pct > 0 else 'in ribasso' if i.pct < 0 else 'in parità'}"
              for i in f.indici]
    conti = [f"{c.nome}: {'guadagno' if (c.pnl_eur or 0) > 0 else 'perdita' if (c.pnl_eur or 0) < 0 else 'in pari'}"
             for c in f.conti if c.pnl_eur is not None]
    dati = {
        "edizione": ed.programma, "indici": indici, "conti": conti,
        "operazioni_eseguite_oggi": "sì" if f.operazioni else "no",
        "posizioni_aperte": [p.nome for p in f.posizioni],
        "segnali_scattati": [s.nome for s in f.segnali if s.scattato],
        "notizie_principali": [n.titolo for n in f.notizie[:3]],
    }
    return ("Scrivi l'«in breve» d'apertura dell'episodio: due o tre frasi che anticipano il tono della giornata "
            "e cosa racconteremo, cominciando con «In breve:». Dati (senza numeri):\n"
            + json.dumps(dati, ensure_ascii=False, indent=1))


def _prompt_notizie(f: Fatti) -> str:
    items = []
    for n in f.notizie[:MAX_NOTIZIE]:
        items.append({"titolo": n.titolo, "titolo_azienda": n.nome, "tema": TIPI_PARLATI.get(n.tipo or "", None),
                      "tono": DIREZIONI_PARLATE.get(n.direzione or "", None), "grave": n.grave,
                      "titolo_che_seguiamo": n.nostra})
    return ("Racconta in italiano queste notizie della giornata, in un unico testo parlato di quattro-otto frasi, "
            "una o due frasi per notizia, partendo da quelle gravi e da quelle sui titoli che seguiamo; traduci e "
            "riassumi i titoli inglesi senza ripeterli alla lettera, chiama le aziende per nome, la Federal Reserve «la Fed»; "
            "distingui ciò che è atteso da ciò che è avvenuto; non ripetere la stessa notizia due volte. Niente numeri. "
            "Notizie:\n" + json.dumps(items, ensure_ascii=False, indent=1))


def pulisci(text: str) -> str:
    text = _THINK.sub("", text or "")
    text = text.replace("<think>", "").replace("</think>", "")
    return " ".join(text.split()).strip().strip('"«»').strip()


_FRASI = re.compile(r"(?<=[.!?…])\s+")
_ELENCO = re.compile(r"^\s*(?:[-•*]|\d+[.)])\s+", re.MULTILINE)


def valida(parte: str, text: str) -> str | None:
    """The accepted text of a piece, None when the answer must be thrown away (see the module). A sentence with a
    number or a forbidden mark is dropped (the rest is kept); list markers and markdown emphasis are removed."""
    raw = _THINK.sub("", text or "").replace("<think>", "").replace("</think>", "")
    raw = _ELENCO.sub("", raw).replace("**", "").replace("__", "")
    frasi = [f for f in _FRASI.split(pulisci(raw)) if f and not _VIETATE.search(f)]
    text = " ".join(frasi).strip()
    lo, hi = LIMITI[parte]
    if not lo <= len(text) <= hi:
        return None
    words = set(re.findall(r"[a-zàèéìòù]+", text.lower()))
    if len(words & _ITALIANE) < 3:
        return None
    if text[-1] not in ".!?…":
        text += "."
    if parte == "in_breve" and not text.lower().startswith("in breve"):
        text = "In breve: " + text[0].lower() + text[1:]
    return text


def _body(model: str, parte: str, prompt: str, attempt: int = 0) -> dict[str, Any]:
    return {"model": model, "temperature": 0.4 if attempt == 0 else 0.2, "max_tokens": MAX_TOKENS[parte],
            "messages": [{"role": "system", "content": SISTEMA}, {"role": "user", "content": prompt}]}


async def narra(sm: async_sessionmaker[AsyncSession], redis, f: Fatti) -> dict[str, str]:
    """{in_breve?, notizie?}: the pieces the model wrote and `valida` accepted; {} when it is off or unreachable.
    Never raises."""
    try:
        async with sm() as s:
            prep = await gateway.prepare_source(s, CONNECTOR)
    except SMTError:
        return {}  # the model is switched off: templates only
    except Exception:
        log.warning("podcast: local model not prepared", exc_info=True)
        return {}
    prep = dataclasses.replace(prep, config={**(prep.config or {}), "timeout_s": TIMEOUT_S})
    pieces = [("in_breve", _prompt_in_breve(f))]
    if f.notizie:
        pieces.append(("notizie", _prompt_notizie(f)))
    out: dict[str, str] = {}
    try:  # an unreachable model (LlmUnavailable) ends the narration: templates for the rest
        async with gateway.use_source(prep, sm, redis) as src:
            for parte, prompt in pieces:
                for attempt in range(TENTATIVI):
                    try:
                        text, secs = await src.chat(  # type: ignore[attr-defined]
                            _body(src.model, parte, prompt, attempt))
                    except LlmRejected as e:
                        log.info("podcast: local model refused %s (%s)", parte, e)
                        break
                    ok = valida(parte, text)
                    log.info("podcast: %s from the local model in %.1f s: %s", parte, secs,
                             "accepted" if ok else "rejected")
                    if ok:
                        out[parte] = ok
                        break
    except LlmUnavailable as e:
        log.info("podcast: local model not answering (%s): templates for the rest", e)
    except Exception:
        log.warning("podcast: local model narration failed", exc_info=True)
    return out
