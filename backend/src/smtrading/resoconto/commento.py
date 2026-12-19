"""The comment of the monthly report. The facts are written here (`fatti`), already formatted as in the PDF; the local
model (through the bus, `newsllm.client`) may only tell them again. What it writes is checked (`verifica`): every
number must be one of the facts' with the same unit and not told with the opposite sign, no number in words, no symbol
or acronym the facts do not have, no advice or forecast. Twice refused, no model, switched off: the fixed sentences
(`frasi_fisse`), made of the same facts. Never an order, never a suggestion to buy or sell."""

import dataclasses
import json
import logging
import re
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.newsllm import settings as gpu_settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable
from smtrading.newsllm.prompt import has_cjk
from smtrading.newsllm.riassunti_verifica import _CAPS, ACRONIMI, input_words, values
from smtrading.primadeiconti.modello import sembra_ordine
from smtrading.reports.pdf import _num, money, pct, signed_money

log = logging.getLogger(__name__)

LAVORO = "resoconto_mensile"
TENTATIVI = 2
TEMPERATURE = (0.2, 0.1)
MAX_TOKENS = 700
TIMEOUT_S = 150.0
TESTO_MIN, TESTO_MAX = 80, 1200
MODELLO, FISSE = "modello", "frasi fisse"

SISTEMA = (
    "Scrivi in italiano semplice il commento di un resoconto mensile di investimenti, per una persona non esperta. "
    "Usa SOLO i fatti che ti vengono dati. Ogni numero va copiato identico, in cifre, con la sua unità (€, %, USD, "
    "punti) e senza cambiare il senso: un numero col segno meno è una perdita o una differenza a sfavore. Non fare "
    "calcoli, non arrotondare, non scrivere numeri in lettere, non spiegare cause che i fatti non dicono. Non dare "
    "consigli, non fare previsioni, non dire di comprare, vendere o cambiare qualcosa. Da quattro a sei frasi brevi, "
    "niente elenchi, niente markdown.")
_SCHEMA = {"type": "object", "properties": {"commento": {"type": "string"}}, "required": ["commento"],
           "additionalProperties": False}

_NUMERO = re.compile(
    r"(?<![\w.,])(?P<segno>[+\-−–])?\s?(?P<n>\d+(?:[.,]\d+)*)\s*(?P<u>€|euro\b|eur\b|%|per ?cento\b|usd\b|dollari\b|\$|"
    r"punti\b|pp\b)?", re.IGNORECASE)
_UNITA = {"€": "eur", "euro": "eur", "eur": "eur", "%": "pct", "percento": "pct", "per cento": "pct", "usd": "usd",
          "dollari": "usd", "$": "usd", "punti": "pp", "pp": "pp"}
_IN_LETTERE = re.compile(
    r"\b(?:due|tre|quattro|cinque|sei|sette|otto|nove|dieci|undici|dodici|tredici|quattordici|quindici|sedici|"
    r"diciassette|diciotto|diciannove|\w*(?:venti|trenta|quaranta|cinquanta|sessanta|settanta|ottanta|novanta)\w*|"
    r"cento|duecento|trecento|mille|\w*mila|milion[ei]|miliard[oi]|metà|doppio|triplo|raddoppi\w*|triplic\w*|"
    r"dimezz\w*)\b", re.IGNORECASE)
_BENE = re.compile(r"guadagn|positiv|cresc|salit|rialz|\butil[ei]\b|\battivo\b|megli|superior|sopra|batt(?:e|uto)",
                   re.IGNORECASE)
_MALE = re.compile(r"perdit|\bpers[oiae]\b|\bperso\b|perde|negativ|\bcal[oai]\b|calat|\bsces|ribass|rosso|inferior|"
                   r"sotto|peggi|diminu|sfavor|indietro|\bmeno\b", re.IGNORECASE)
_CONSIGLI = re.compile(
    r"\b(?:dovre\w+|bisogn\w+|converre\w+|conviene|consigli\w*|suggeri\w*|raccomand\w*|opportun[oi]|è meglio|"
    r"sarebbe meglio|occorre|prossim[oi] mes[ei]|in futuro|previsto|prevede|si prevede|probabilmente|potrebbe\w*|"
    r"comprare|vendere|acquistare|investire)\b", re.IGNORECASE)
_FRASE = re.compile(r"(?<=[.!?;])\s+")
_PEZZO = re.compile(r"(?<=[,:])\s+")  # a comma inside a number has no space after it
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def punti(v: Decimal) -> str:
    return ("+" if v > 0 else "") + _num(v) + " punti"


def _parziale(d: dict[str, Any]) -> str:
    return f" (mese ancora in corso, dati fino al giorno {d['to'].day})" if d["mese"].parziale else ""


def fatti(d: dict[str, Any]) -> str:
    """One fact per line, with the PDF's formats; a value that is not known is left out."""
    t, c, g, k = d["total"], d["costi"], d["guasti"], d["chiuse"]
    out = [f"Mese: {d['mese'].nome}{_parziale(d)}"]
    if t["change_eur"] is not None:
        out.append(f"Risultato dei conti reali nel mese, senza contare versamenti e prelievi: "
                   f"{signed_money(t['change_eur'])}"
                   + (f", cioè {pct(t['return_pct'])}" if t["return_pct"] is not None else ""))
    if t["end_eur"] is not None:
        out.append(f"Valore dei conti reali: {money(t['start_eur'])} all'inizio, {money(t['end_eur'])} alla fine")
    if t.get("flows_eur"):
        out.append(f"Versamenti meno prelievi del mese: {signed_money(t['flows_eur'])}")
    for p in d["portfolios"] if len(d["portfolios"]) > 1 else []:
        if p["change_eur"] is not None:
            out.append(f"{p['name']}: {signed_money(p['change_eur'])}"
                       + (f", {pct(p['return_pct'])}" if p["return_pct"] is not None else ""))
    for b in d["benchmarks"]:
        if b["change_pct"] is not None:
            out.append(f"Indice {b['label']} nel mese: {pct(b['change_pct'])}"
                       + (f"; differenza dei nostri conti rispetto a {b['label']}: {punti(b['diff_pp'])}"
                          if b["diff_pp"] is not None else ""))
    out.append(f"Operazioni chiuse nel mese: {k['chiuse']}"
               + (f", di cui {k['in_guadagno']} in guadagno e {k['in_perdita']} in perdita" if k["chiuse"] else ""))
    for nome, items in (("migliore", k["migliori"]), ("peggiore", k["peggiori"])):
        if items:
            out.append(f"Operazione {nome}: {items[0]['symbol']}, {signed_money(items[0]['net_pnl_eur'])}")
    out.append(f"Posizioni ancora aperte: {len(d['posizioni'])}")
    if c["runs"]:
        out.append(f"Costo degli agenti: {_num(c['cost_usd'])} USD"
                   + (f", circa {money(c['cost_eur'])}" if c["cost_eur"] is not None else ""))
        if c["netto_eur"] is not None:
            out.append(f"Risultato del mese tolto il costo degli agenti: {signed_money(c['netto_eur'])}")
    out.append(f"Ordini rifiutati: {g['rifiuti_totale']}"
               + (f" (motivo più frequente: {g['rifiuti'][0]['motivo']}, {g['rifiuti'][0]['n']})"
                  if g["rifiuti"] else ""))
    out.append(f"Blocchi delle aperture: {len(g['blocchi'])}; fermi d'emergenza: {len(g['fermi'])}; "
               f"interruzioni del sistema: {len(g['buchi'])}")
    return "\n".join(out)


def frasi_fisse(d: dict[str, Any]) -> str:
    """The comment without the model: short sentences on the same facts."""
    t, c, g, k = d["total"], d["costi"], d["guasti"], d["chiuse"]
    chi = "Finora nel mese" if d["mese"].parziale else f"A {d['mese'].nome}"
    out = []
    ch = t["change_eur"]
    if ch is None:
        out.append("Il risultato del mese non è disponibile: mancano i valori dei conti o un cambio.")
    elif ch == 0:
        out.append(f"{chi} i conti reali sono rimasti fermi, senza contare versamenti e prelievi.")
    else:
        verbo = "hanno guadagnato" if ch > 0 else "hanno perso"
        perc = f" ({pct(t['return_pct'])})" if t["return_pct"] is not None else ""
        out.append(f"{chi} i conti reali {verbo} {money(abs(ch))}{perc}, senza contare versamenti e prelievi.")
    b = next((b for b in d["benchmarks"] if b["diff_pp"] is not None), None)
    if b is not None:
        dif = b["diff_pp"]
        out.append(f"L'indice {b['label']} ha fatto {pct(b['change_pct'])}: i conti sono "
                   + ("in linea con l'indice." if dif == 0 else
                      f"{'sopra' if dif > 0 else 'sotto'} di {_num(abs(dif))} punti."))
    if k["chiuse"]:
        una = k["chiuse"] == 1
        out.append(f"{'È stata chiusa' if una else 'Sono state chiuse'} {k['chiuse']} "
                   f"{'operazione' if una else 'operazioni'}: {k['in_guadagno']} in guadagno, "
                   f"{k['in_perdita']} in perdita.")
    else:
        out.append("Nessuna operazione è stata chiusa.")
    if c["netto_eur"] is not None and c["runs"]:
        n = c["netto_eur"]
        out.append(f"Gli agenti sono costati circa {money(c['cost_eur'])}: tolto questo costo il risultato è "
                   f"{signed_money(n)}.")
    if g["rifiuti_totale"] or g["blocchi"] or g["fermi"] or g["buchi"]:
        out.append(f"Cosa non è andato: ordini rifiutati {g['rifiuti_totale']}, blocchi delle aperture "
                   f"{len(g['blocchi'])}, fermi d'emergenza {len(g['fermi'])}, interruzioni del sistema "
                   f"{len(g['buchi'])}.")
    else:
        out.append("Nessun ordine rifiutato, nessun blocco e nessun fermo registrato.")
    return " ".join(out)


def _numeri(text: str) -> list[tuple[str, set[Decimal], str, str | None]]:
    """(as written, its possible values, sign «+» | «-» | «», unit) of every number."""
    out = []
    for m in _NUMERO.finditer(text):
        s = m["segno"] or ""
        u = re.sub(r"\s+", " ", m["u"].lower()) if m["u"] else None
        out.append((m[0].strip(), values(m["n"]), "+" if s == "+" else "-" if s else "", _UNITA.get(u) if u else None))
    return out


def verifica(testo: Any, facts: str) -> tuple[str | None, list[str]]:
    """(the cleaned comment, []) or (None, the reasons, in plain Italian: they go back to the model)."""
    if not isinstance(testo, str) or not testo.strip():
        return None, ["commento vuoto"]
    t = " ".join(testo.split())
    scarti: list[str] = []
    if not TESTO_MIN <= len(t) <= TESTO_MAX:
        scarti.append(f"lunghezza non adatta ({len(t)} caratteri: da {TESTO_MIN} a {TESTO_MAX})")
    if has_cjk(t):
        scarti.append("caratteri cinesi o giapponesi")
    if re.search(r"[*#`|]|https?:", t):
        scarti.append("niente markdown o indirizzi")
    if sembra_ordine(t) or _CONSIGLI.search(t):
        scarti.append("sembra un consiglio o una previsione: descrivi solo il mese passato")
    if m := _IN_LETTERE.search(t):
        scarti.append(f"numero in lettere: «{m[0]}»; usa le cifre dei fatti o togli la frase")
    noti = _numeri(facts)
    for frase in _FRASE.split(t):
        perdita_detta = bool(_MALE.search(frase))
        for pezzo in _PEZZO.split(frase):  # the words beside a number give its direction
            bene, male = bool(_BENE.search(pezzo)), bool(_MALE.search(pezzo))
            for scritto, vals, segno, unita in _numeri(pezzo):
                same = [f for f in noti if f[1] & vals]
                if not same:
                    scarti.append(f"numero non presente nei fatti: {scritto}")
                    continue
                if unita is not None:
                    same = [f for f in same if f[3] == unita]
                    if not same:
                        scarti.append(f"unità sbagliata: {scritto}")
                        continue
                segni = {f[2] for f in same}
                if segni == {"-"}:
                    storto = segno == "+" or (bene and not male) or (segno != "-" and not perdita_detta)
                else:
                    storto = segni == {"+"} and (segno == "-" or (male and not bene))
                if storto:
                    scarti.append(f"senso sbagliato per {scritto}: nei fatti è "
                                  + ("negativo" if "-" in segni else "positivo"))
    words = input_words(facts) | ACRONIMI
    for w in _CAPS.findall(t):
        if w not in words:
            scarti.append(f"sigla non presente nei fatti: {w}")
    scarti = list(dict.fromkeys(scarti))
    return (None, scarti) if scarti else (t, [])


def corpo(model: str, facts: str, scarti: list[str], attempt: int) -> dict[str, Any]:
    prompt = f"Ecco i fatti del mese.\n\n{facts}\n\nScrivi il commento in JSON: {{\"commento\": \"…\"}}."
    if scarti:
        prompt += "\n\nLa risposta precedente è stata scartata; riscrivila correggendo:\n" + "\n".join(
            f"- {s}" for s in scarti[:8])
    return {"model": model, "temperature": TEMPERATURE[min(attempt, len(TEMPERATURE) - 1)], "max_tokens": MAX_TOKENS,
            "messages": [{"role": "system", "content": SISTEMA}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "commento", "schema": _SCHEMA}}}


async def scrivi(chat: Callable[[dict[str, Any]], Awaitable[tuple[str, float]]], model: str,
                 facts: str) -> tuple[str | None, str]:
    """(the checked comment or None, «ok» | «scartato: …»); LlmUnavailable propagates."""
    scarti: list[str] = []
    for attempt in range(TENTATIVI):
        text, _ = await chat(corpo(model, facts, scarti, attempt))
        try:
            raw = json.loads(_FENCE.sub("", (text or "").strip()))
        except ValueError:
            raw = None
        if not isinstance(raw, dict):
            scarti = ["la risposta non è l'oggetto JSON richiesto"]
            continue
        out, scarti = verifica(raw.get("commento"), facts)
        if out is not None:
            return out, "ok"
    return None, ("scartato: " + "; ".join(scarti))[:400]


async def commenta(sm: async_sessionmaker, redis: Any, d: dict[str, Any]) -> dict[str, Any]:
    """{testo, fonte, esito, modello}: never raises for the model, the report goes out anyway."""
    def fisse(esito: str, model: str | None = None) -> dict[str, Any]:
        return {"testo": frasi_fisse(d), "fonte": FISSE, "esito": esito, "modello": model}

    async with sm() as s:
        acceso = (await gpu_settings.load_switches(s))[gpu_settings.MASTER]
        model = await gpu_settings.job_model(s, LAVORO)
        if not acceso or model is None:
            return fisse("nessun modello scelto" if acceso else "modello locale spento", model)
        try:
            prep = await gpu_settings.prepare(s, LAVORO)
        except (SMTError, ValueError):
            return fisse("modello locale non disponibile", model)
    prep = dataclasses.replace(prep, config={**(prep.config or {}), "timeout_s": TIMEOUT_S})
    try:
        async with gateway.use_source(prep, sm, redis) as src:
            testo, esito = await scrivi(src.chat, model, fatti(d))  # type: ignore[attr-defined]
    except (LlmUnavailable, SMTError):
        return fisse("modello locale non raggiungibile", model)
    except LlmRejected:
        return fisse("richiesta rifiutata dal modello", model)
    except Exception:
        log.warning("resoconto mensile: comment failed", exc_info=True)
        return fisse("errore nella scrittura del commento", model)
    if testo is None:
        log.warning("resoconto mensile: model's comment refused (%s)", esito)
        return fisse(esito, model)
    return {"testo": testo, "fonte": MODELLO, "esito": "ok", "modello": model}
