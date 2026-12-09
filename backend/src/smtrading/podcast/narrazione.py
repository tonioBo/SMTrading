"""The local model's part of the podcast (Qwen on the home PC, `newsllm.client.LocalLlm.chat`; llama-swap queues it
after any classification in progress): the day's news (titles often in English) told in Italian, ONE sentence per
news item, in order, as JSON ({frasi: [...]}, the item count fixed by the schema).

The model never writes a number: every figure of the episode comes from SMTrading's templates (`copione`). Each
sentence is checked on its own (`valida_frase`): Italian, of sensible length, without digits, number words of a
figure («per cento», «virgola», «miliardi»…) or markdown, naming the item's company; a refused sentence is replaced by
that item's template line, and there are never more sentences than items (nothing the model adds survives). The
model is asked at most twice (the better answer is kept). Switched off (`modello` off on «Elaborazioni GPU»),
unreachable or slow: the templates alone, the episode still goes out."""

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
from smtrading.podcast.copione import DIREZIONI_PARLATE, TIPI_PARLATI, Fatti, Notizia

log = logging.getLogger(__name__)

MAX_NOTIZIE = 6
FRASE_MIN, FRASE_MAX = 25, 320
MAX_TOKENS = 900
TIMEOUT_S = 150.0
TENTATIVI = 2

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_VIETATE = re.compile(
    r"\d|per ?cento|percent|virgola|milion|miliard|\bmila\b|dollar|euro\b|\$|€|%|https?:|\*|#|\n",
    re.IGNORECASE)
_ITALIANE = {"il", "la", "di", "che", "e", "per", "un", "una", "del", "della", "con", "sono", "è", "oggi", "le", "i",
             "ha", "in", "su", "a", "da", "al", "alla", "dei", "delle", "si", "lo", "gli", "nel", "nella"}
_APOSTROFO = re.compile(r"\b([Uu])n'(\w+o)\b")  # «un'aggiustamento» → «un aggiustamento»

SISTEMA = (
    "Sei la conduttrice di un podcast finanziario italiano di fine giornata, voce calda e chiara. Scrivi SOLO testo "
    "da leggere ad alta voce, in italiano corretto e naturale. Regole assolute: non scrivere MAI cifre, numeri, "
    "percentuali, prezzi, importi o date (i numeri li legge un altro segmento); non inventare nulla che non sia nel "
    "titolo della notizia; niente markdown, niente emoji; non dare consigli d'investimento.")


def _items(f: Fatti) -> list[Notizia]:
    return f.notizie[:MAX_NOTIZIE]


def _prompt_notizie(f: Fatti) -> str:
    items = []
    for i, n in enumerate(_items(f), 1):
        items.append({"n": i, "titolo": n.titolo, "azienda": n.nome,
                      "tema": TIPI_PARLATI.get(n.tipo or "", None),
                      "tono": DIREZIONI_PARLATE.get(n.direzione or "", None), "grave": n.grave})
    return (f"Ecco {len(items)} notizie della giornata (titoli spesso in inglese). Per OGNUNA scrivi una sola frase "
            "in italiano che la racconta, nello stesso ordine, senza aggiungere notizie né fatti che non sono nel "
            "titolo; se c'è l'azienda, nominala con il nome dato in «azienda»; chiama la Federal Reserve «la Fed»; "
            "distingui ciò che è atteso da ciò che è avvenuto. Niente numeri. Rispondi con il JSON "
            "{\"frasi\": [una frase per notizia]}.\nNotizie:\n" + json.dumps(items, ensure_ascii=False, indent=1))


def _schema(n: int) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": ["frasi"],
            "properties": {"frasi": {"type": "array", "minItems": n, "maxItems": n,
                                     "items": {"type": "string", "maxLength": FRASE_MAX}}}}


def pulisci(text: str) -> str:
    text = _THINK.sub("", text or "")
    text = text.replace("<think>", "").replace("</think>", "")
    return " ".join(text.split()).strip().strip('"«»').strip()


def _nomi(n: Notizia) -> set[str]:
    out = set()
    if n.nome:
        out.add(n.nome.split()[0].lower())
    if n.simbolo:
        out.add(n.simbolo.split(".")[0].lower())
    return out


def valida_frase(n: Notizia, text: Any) -> str | None:
    """The accepted sentence for news item `n`, None when it must be replaced by the template line: Italian, one
    sentence of FRASE_MIN–FRASE_MAX characters, no number or forbidden mark, and naming the item's company (its
    name's first word or its ticker) when it has one."""
    if not isinstance(text, str):
        return None
    text = _APOSTROFO.sub(r"\1n \2", pulisci(text))
    if not FRASE_MIN <= len(text) <= FRASE_MAX or _VIETATE.search(text):
        return None
    words = set(re.findall(r"[a-zàèéìòù]+", text.lower()))
    if len(words & _ITALIANE) < 2:
        return None
    nomi = _nomi(n)
    if nomi and not any(x in text.lower() for x in nomi):
        return None
    return text if text[-1] in ".!?…" else text + "."


def valida(f: Fatti, text: str) -> list[str | None] | None:
    """One entry per news item (the accepted sentence or None); None when the answer is not the JSON asked for."""
    try:
        raw = json.loads(pulisci(text))
    except ValueError:
        return None
    frasi = raw.get("frasi") if isinstance(raw, dict) else None
    if not isinstance(frasi, list):
        return None
    items = _items(f)
    return [valida_frase(n, frasi[i] if i < len(frasi) else None) for i, n in enumerate(items)]


def _body(model: str, f: Fatti, attempt: int = 0) -> dict[str, Any]:
    n = len(_items(f))
    return {"model": model, "temperature": 0.3 if attempt == 0 else 0.1, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SISTEMA}, {"role": "user", "content": _prompt_notizie(f)}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "notizie", "schema": _schema(n)}}}


async def narra(sm: async_sessionmaker[AsyncSession], redis, f: Fatti) -> dict[str, Any]:
    """{notizie: [sentence | None per item]} when the model gave at least one valid sentence; {} when it is off,
    unreachable or gave nothing usable. Never raises."""
    try:
        async with sm() as s:
            prep = await gateway.prepare_source(s, CONNECTOR)
    except SMTError:
        return {}  # the model is switched off: templates only
    except Exception:
        log.warning("podcast: local model not prepared", exc_info=True)
        return {}
    prep = dataclasses.replace(prep, config={**(prep.config or {}), "timeout_s": TIMEOUT_S})
    if not f.notizie:
        return {}
    best: list[str | None] | None = None
    try:  # an unreachable model (LlmUnavailable) ends the narration: templates
        async with gateway.use_source(prep, sm, redis) as src:
            for attempt in range(TENTATIVI):
                try:
                    text, secs = await src.chat(_body(src.model, f, attempt))  # type: ignore[attr-defined]
                except LlmRejected as e:
                    log.info("podcast: local model refused the news (%s)", e)
                    break
                frasi = valida(f, text)
                ok = sum(1 for x in frasi or [] if x)
                log.info("podcast: news from the local model in %.1f s: %d of %d sentences accepted", secs, ok,
                         len(_items(f)))
                if frasi is not None and (best is None or ok > sum(1 for x in best if x)):
                    best = frasi
                if best is not None and all(best):
                    break
    except LlmUnavailable as e:
        log.info("podcast: local model not answering (%s): templates", e)
    except Exception:
        log.warning("podcast: local model narration failed", exc_info=True)
    return {"notizie": best} if best and any(best) else {}
