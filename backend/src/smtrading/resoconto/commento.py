"""The comment of the monthly report, made only of sentences written here from the month's numbers (`frasi`). The
`fissa` ones (result, indices, operations, what went wrong, what is missing) are always there; the local model,
when one is chosen, only picks which of the others to add, by their id. Nothing it writes ever reaches the report:
checking a free text let false statements and advice through (review of 19/12). No model, switched off, or an answer
out of the list twice: the fixed sentences alone."""

import dataclasses
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.newsllm import settings as gpu_settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.reports.pdf import _num, money, pct, signed_money

log = logging.getLogger(__name__)

LAVORO = "resoconto_mensile"
TENTATIVI = 2
MASSIMO = 3  # sentences the model may add
MAX_TOKENS = 200
TIMEOUT_S = 150.0
MODELLO, FISSE = "modello", "frasi fisse"

SISTEMA = (
    "Scegli quali frasi, già scritte, aggiungere al commento di un resoconto mensile per una persona non esperta: "
    "quelle che aiutano di più a capire il mese. Rispondi solo con gli identificativi, da 1 a 3, in JSON. Non scrivere "
    "testo tuo.")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


@dataclass(frozen=True)
class Frase:
    id: str
    testo: str
    fissa: bool = False


def punti(v: Any) -> str:
    return ("+" if v > 0 else "") + _num(v) + " punti"


def _confronto(b: dict[str, Any]) -> str:
    out = f"{b['label']} {pct(b['change_pct'])}"
    dif = b["diff_pp"]
    if dif is None:
        return out
    return out + (" (i conti sono in linea)" if dif == 0 else
                  f" (i conti sono {'sopra' if dif > 0 else 'sotto'} di {_num(abs(dif))} punti)")


def frasi(d: dict[str, Any]) -> list[Frase]:
    """Every sentence of this month, in the order they are printed; one about an unknown value is left out."""
    t, g, k = d["total"], d["guasti"], d["chiuse"]
    chi = "Finora nel mese" if d["mese"].parziale else f"A {d['mese'].nome}"
    out: list[Frase] = []

    def add(id_: str, testo: str, fissa: bool = False) -> None:
        out.append(Frase(id_, testo, fissa))

    ch = t["change_eur"]
    if ch is None:
        add("risultato", "Il risultato del mese non è disponibile: mancano i valori dei conti o un cambio.", True)
    elif ch == 0:
        add("risultato", f"{chi} i conti reali sono rimasti fermi, senza contare versamenti e prelievi.", True)
    else:
        perc = f" ({pct(t['return_pct'])})" if t["return_pct"] is not None else ""
        add("risultato", f"{chi} i conti reali {'hanno guadagnato' if ch > 0 else 'hanno perso'} {money(abs(ch))}"
                         f"{perc}, senza contare versamenti e prelievi.", True)
    if t["start_eur"] is not None and t["end_eur"] is not None:
        add("valore", f"Valevano {money(t['start_eur'])} all'inizio e {money(t['end_eur'])} alla fine.")
    if t.get("flows_eur"):
        add("versamenti", f"Versamenti meno prelievi del mese: {signed_money(t['flows_eur'])}, non contati nel risultato.")
    conti = [p for p in d["portfolios"] if p["change_eur"] is not None]
    if len(conti) > 1:
        add("conti", "Conto per conto: " + "; ".join(f"{p['name']} {signed_money(p['change_eur'])}" for p in conti)
            + ".")
    noti = [b for b in d["benchmarks"] if b["change_pct"] is not None]
    if noti:
        add("indici", "Confronto con gli indici: " + "; ".join(_confronto(b) for b in noti) + ".", True)
    if k["chiuse"]:
        una = k["chiuse"] == 1
        add("operazioni", f"{'È stata chiusa' if una else 'Sono state chiuse'} {k['chiuse']} "
                          f"{'operazione' if una else 'operazioni'}: {k['in_guadagno']} in guadagno, "
                          f"{k['in_perdita']} in perdita.", True)
    else:
        add("operazioni", "Nessuna operazione è stata chiusa.", True)
    if k["migliori"] and k["peggiori"]:  # together: the best alone would flatter the month
        su, giu = k["migliori"][0], k["peggiori"][0]
        add("estremi", f"L'operazione migliore è stata {su['symbol']} ({signed_money(su['net_pnl_eur'])}), la "
                       f"peggiore {giu['symbol']} ({signed_money(giu['net_pnl_eur'])}).")
    if n := len(d["posizioni"]):
        add("posizioni", f"{'Resta aperta 1 posizione' if n == 1 else f'Restano aperte {n} posizioni'}.")
    if g["rifiuti_totale"] or g["blocchi"] or g["fermi"] or g["buchi"]:
        add("guasti", f"Cosa non è andato: ordini rifiutati {g['rifiuti_totale']}, blocchi delle aperture "
                      f"{len(g['blocchi'])}, fermi d'emergenza {len(g['fermi'])}, interruzioni del sistema "
                      f"{len(g['buchi'])}.", True)
    else:
        add("guasti", "Nessun ordine rifiutato, nessun blocco e nessun fermo registrato.", True)
    if d["manca"]:
        add("manca", f"Mancano ancora: {'; '.join(d['manca'])}.", True)
    return out


def _testo(tutte: list[Frase], scelte: set[str]) -> str:
    return " ".join(f.testo for f in tutte if f.fissa or f.id in scelte)


def frasi_fisse(d: dict[str, Any]) -> str:
    return _testo(frasi(d), set())


def corpo(model: str, tutte: list[Frase], attempt: int) -> dict[str, Any]:
    libere = [f for f in tutte if not f.fissa]
    prompt = ("Queste frasi ci sono già:\n" + "\n".join(f"- {f.testo}" for f in tutte if f.fissa)
              + "\n\nPuoi aggiungere:\n" + "\n".join(f"- {f.id}: {f.testo}" for f in libere)
              + '\n\nRispondi in JSON: {"scelte": ["identificativo"]}.')
    if attempt:
        prompt += " La risposta precedente non era valida: usa solo gli identificativi dell'elenco."
    schema = {"type": "object", "required": ["scelte"], "additionalProperties": False, "properties": {"scelte": {
        "type": "array", "minItems": 1, "maxItems": MASSIMO, "items": {"type": "string", "enum": [f.id for f in libere]}}}}
    return {"model": model, "temperature": 0.1, "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SISTEMA}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "scelte", "schema": schema}}}


def _scelte(text: str | None, ammesse: set[str]) -> set[str] | None:
    """The ids of a valid answer; None for anything else (another key, an unknown id, free text)."""
    try:
        raw = json.loads(_FENCE.sub("", (text or "").strip()))
    except ValueError:
        return None
    if not isinstance(raw, dict) or set(raw) != {"scelte"} or not isinstance(raw["scelte"], list):
        return None
    ids = raw["scelte"]
    if not 1 <= len(ids) <= MASSIMO or not all(isinstance(i, str) and i in ammesse for i in ids):
        return None
    return set(ids)


async def scegli(chat: Callable[[dict[str, Any]], Awaitable[tuple[str, float]]], model: str,
                 d: dict[str, Any]) -> tuple[str | None, str]:
    """(the comment with the chosen sentences, «ok») or (None, «scartato: …»); LlmUnavailable propagates."""
    tutte = frasi(d)
    ammesse = {f.id for f in tutte if not f.fissa}
    for attempt in range(TENTATIVI):
        text, _ = await chat(corpo(model, tutte, attempt))
        ids = _scelte(text, ammesse)
        if ids is not None:
            return _testo(tutte, ids), "ok"
    return None, "scartato: la risposta non è una scelta fra le frasi pronte"


async def commenta(sm: async_sessionmaker, redis: Any, d: dict[str, Any]) -> dict[str, Any]:
    """{testo, fonte, esito, modello}: never raises for the model, the report goes out anyway."""
    def fisse(esito: str, model: str | None = None) -> dict[str, Any]:
        return {"testo": frasi_fisse(d), "fonte": FISSE, "esito": esito, "modello": model}

    async with sm() as s:
        acceso = (await gpu_settings.load_switches(s))[gpu_settings.MASTER]
        model = await gpu_settings.job_model(s, LAVORO)
        if not acceso or model is None:
            return fisse("nessun modello scelto" if acceso else "modello locale spento", model)
        if all(f.fissa for f in frasi(d)):
            return fisse("nessuna frase da scegliere", model)
        try:
            prep = await gpu_settings.prepare(s, LAVORO)
        except (SMTError, ValueError):
            return fisse("modello locale non disponibile", model)
    prep = dataclasses.replace(prep, config={**(prep.config or {}), "timeout_s": TIMEOUT_S})
    try:
        async with gateway.use_source(prep, sm, redis) as src:
            testo, esito = await scegli(src.chat, model, d)  # type: ignore[attr-defined]
    except (LlmUnavailable, SMTError):
        return fisse("modello locale non raggiungibile", model)
    except LlmRejected:
        return fisse("richiesta rifiutata dal modello", model)
    except Exception:
        log.warning("resoconto mensile: comment failed", exc_info=True)
        return fisse("errore nella scelta delle frasi", model)
    if testo is None:
        log.warning("resoconto mensile: model's choice refused")
        return fisse(esito, model)
    return {"testo": testo, "fonte": MODELLO, "esito": "ok", "modello": model}
