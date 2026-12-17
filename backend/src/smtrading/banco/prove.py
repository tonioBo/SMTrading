"""The tests of every use: `prova(ctx, uso, modello)` → `Risultato`; `esegui(ctx, usi, modelli)` runs them model by
model (llama-swap holds one model at a time: all of a model's uses, then the next model).

LLM uses ask each case as one chat request (system: the use's instruction; user: the case; temperature 0, a JSON
object, thinking off as the jobs ask it) and score the answer with `controlli`. A model that does not answer
STOP_AFTER_UNREACHABLE times in a row is «non raggiungibile»: its other uses are skipped. A request refused (HTTP
400/413/422) is a case scored 0. With `ctx.stop_dopo` an LLM use × model out of range on its first cases (too slow or
too poor, `fuori_range`) is stopped there: stato «fermato», the partial cases kept."""

import base64
import itertools
import json
import logging
import math
import re
import statistics
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

from smtrading.banco import controlli as c
from smtrading.banco import grafici, motori, oro, usi
from smtrading.banco.misure import bootstrap, mediana, tok_s
from smtrading.banco.motori import Contesto, Irraggiungibile, NonDisponibile
from smtrading.banco.rapporto import (
    FERMATO,
    NON_DISPONIBILE,
    NON_RAGGIUNGIBILE,
    OK,
    Caso,
    Risultato,
)
from smtrading.banco.usi import Uso
from smtrading.newsllm.client import LlmRejected, LlmUnavailable, LocalLlm
from smtrading.newsllm.regista import BANCO

log = logging.getLogger(__name__)

STOP_AFTER_UNREACHABLE = 3
MAX_TOKENS = 700
NOTIZIE_DAL_DB = 200  # newest titles read for the groups of «riassunti» and the titles of «traduzione»
GRUPPI_DAL_DB = 5
TITOLI_PER_GRUPPO = 5
MIN_TITOLI_PER_GRUPPO = 3
PAROLE_GRUPPO = (25, 150)
TRADUZIONI_DAL_DB = 6
NOTIZIE_N = 200
# previsione: ORIGINI walk-forward origins per symbol, PASSO days apart, ORIZZONTE days ahead, CONTESTO days of history
ORIZZONTE, ORIGINI, PASSO, CONTESTO = 5, 10, 5, 256
# visione: FINESTRE charts per symbol, PASSO_FINESTRE days apart
FINESTRE, PASSO_FINESTRE = 3, 20
SISTEMA = "Rispondi sempre e solo con un oggetto JSON valido, senza testo prima o dopo."


def _limita(ctx: Contesto, items: list[Any]) -> list[Any]:
    return items[:ctx.n] if ctx.n else items


# -- early stop «fuori range» ----------------------------------------------------------------------------------------


def _num(x: float) -> str:
    """19.8 → «19,8», 4.0 → «4»."""
    return f"{x:.1f}".removesuffix(".0").replace(".", ",")


def fuori_range(ctx: Contesto, u: Uso, casi: list[Caso]) -> str | None:
    """The Italian reason to stop `u` now (exactly `ctx.stop_dopo` cases done, the use has a limit in
    `usi.STOP_SECONDI`), else None. Speed: the median seconds of cases 2..K (the first loads the model); quality: the
    mean score of the K cases."""
    k = ctx.stop_dopo
    limite = usi.STOP_SECONDI.get(u.id)
    if not k or limite is None or len(casi) != k:
        return None
    motivi = []
    secs = mediana([x.secondi for x in casi[1:k]])
    if secs is not None and secs > limite:
        motivi.append(f"{_num(secs)} s per caso (limite {_num(limite)} s)")
    punti = [x.punteggio for x in casi[:k] if x.punteggio is not None]
    if punti and statistics.fmean(punti) < usi.STOP_PUNTEGGIO_MIN:
        motivi.append(f"punteggio {_num(statistics.fmean(punti))} (minimo {_num(usi.STOP_PUNTEGGIO_MIN)})")
    if not motivi:
        return None
    log.warning("modelli-valuta: %s stopped out of range", u.id)
    return f"fuori range: {' e '.join(motivi)} sui primi {k} casi"


def _ferma(res: Risultato, motivo: str) -> Risultato:
    res.stato, res.motivo = FERMATO, motivo
    return res


# -- llm -----------------------------------------------------------------------------------------------------------


def _body(modello: str, istruzione: str, testo: str, schema: dict[str, Any] | None = None,
          nome: str = "risposta") -> dict[str, Any]:
    fmt = ({"type": "json_schema", "json_schema": {"name": nome, "strict": True, "schema": schema}} if schema
           else {"type": "json_object"})
    return {"model": modello, "temperature": 0, "max_tokens": MAX_TOKENS, "response_format": fmt,
            "messages": [{"role": "system", "content": f"{istruzione}\n{SISTEMA}"}, {"role": "user", "content": testo}]}


Valuta = Callable[[str], tuple[float, bool | None, str | None]]  # answer → (score, valid JSON, note)


async def _chiedi(ctx: Contesto, u: Uso, modello: str,
                  richieste: list[tuple[str, dict[str, Any], Valuta]]) -> Risultato:
    """Every request in turn; the cases scored by their `Valuta`."""
    src = LocalLlm({"base_url": ctx.llm_url, "model": modello, "timeout_s": ctx.timeout_s, "lavoro": BANCO,
                    **ctx.llm_bus()}, ctx.http)
    res = Risultato(uso=u.id, modello=modello)
    failures = 0
    for cid, body, valuta in richieste:
        try:
            text, secs, timings = await src.chat_timed(body)
        except LlmRejected as e:
            res.casi.append(Caso(cid, 0.0, nota=f"richiesta rifiutata ({e})"))
        except LlmUnavailable as e:
            failures += 1
            if failures >= STOP_AFTER_UNREACHABLE:
                res.stato, res.motivo = NON_RAGGIUNGIBILE, str(e)
                log.warning("modelli-valuta: %s not answering on %s", modello, u.id)
                return res
            res.casi.append(Caso(cid, 0.0, nota=str(e)))
        else:
            failures = 0
            if modello not in ctx.vram:  # loaded now: what it took on the GPU
                ctx.vram[modello] = await src.vram_mib()
            score, ok, nota = valuta(text)
            res.casi.append(Caso(cid, score, secs, ok, tok_s(timings)[0], nota, uscita=text))
        if motivo := fuori_range(ctx, u, res.casi):
            _ferma(res, motivo)
            break
    res.vram = ctx.vram.get(modello)
    return res


def _testo_caso(caso: dict[str, Any], campi: dict[str, str]) -> str:
    lista = "\n".join(f"- {k}: {v}" for k, v in campi.items())
    return (f"Testo:\n<<<\n{caso['testo']}\n>>>\n\nCampi da restituire (null se il dato non c'è nel testo):\n{lista}\n"
            "Rispondi solo con il JSON con esattamente questi campi.")


_OPZIONE = re.compile(r"(?<!\w)'([\w\-]+)'")  # 'sopra', 'in_linea' (not the apostrophe of «dell'anno»)
_TIPI_JSON = {bool: "boolean", int: "number", float: "number", str: "string"}


def _proprieta(campo: str, descrizione: str, ori: list[Any]) -> dict[str, Any]:
    """The schema of one field: its type from the gold answers of the whole file (never from the one case: no hint
    of its answer), null always allowed («null se il dato non c'è»); a list is an array of strings; a string field
    whose description quotes its values ('sopra', 'sotto' o 'in_linea') and whose gold answers are all among them is
    an enum, as the production jobs constrain their closed sets."""
    valori = [v for v in ori if v is not None]
    if valori and all(isinstance(v, list) for v in valori):
        return {"type": "array", "items": {"type": "string"}}
    tipi = sorted({_TIPI_JSON.get(type(v), "string") for v in valori})
    opzioni = list(dict.fromkeys(_OPZIONE.findall(descrizione)))
    if (len(opzioni) >= 2 and tipi in ([], ["string"])
            and all(any(a in opzioni for a in v.split("|")) for v in valori)):
        return {"type": ["string", "null"], "enum": [*opzioni, None]}
    if not tipi:  # no gold answer to learn the type from
        tipi = ["string", "number"] if ori else ["string"]
    return {"type": [*tipi, "null"]}


def schema_estrazione(data: dict[str, Any], caso: dict[str, Any]) -> dict[str, Any]:
    """The JSON schema of one extraction case, as the production jobs send theirs (newsllm, umore, documenti,
    fontieu): exactly the case's fields (its own `campi` or the file's), all required, nothing else. Without it
    (a bare JSON object) models misspelt keys («umor», «sopresa») and lost cases a real run would not lose."""
    campi = caso.get("campi") or data["campi"]
    ori: dict[str, list[Any]] = {}
    for k in data["casi"]:
        for nome, v in (k.get("atteso") or {}).items():
            ori.setdefault(nome, []).append(v)
    props = {nome: _proprieta(nome, str(desc), ori.get(nome, [])) for nome, desc in campi.items()}
    return {"type": "object", "properties": props, "required": list(campi), "additionalProperties": False}


async def _estrazione(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    """Fixed cases with known answers: extraction, labels, sets; «binaria» uses score the F1 of one field."""
    data = usi.casi(u.id)
    casi = _limita(ctx, data["casi"])
    campo = data.get("campo_binario")
    coppie: dict[str, tuple[bool, bool]] = {}

    def valuta_per(caso: dict[str, Any]) -> Valuta:
        def valuta(text: str) -> tuple[float, bool | None, str | None]:
            got = c.leggi_json(text)
            if campo:
                pred = got.get(campo) if got else None
                pred_b = pred is True or (isinstance(pred, str) and c.uguale(True, pred))
                coppie[caso["id"]] = (bool(caso["atteso"][campo]), pred_b)
            score = c.estrazione(caso["atteso"], got)
            return score, got is not None, None if score == 100 else f"risposta: {text[:300]}"
        return valuta

    res = await _chiedi(ctx, u, modello, [
        (k["id"], _body(modello, data["istruzione"], _testo_caso(k, k.get("campi") or data["campi"]),
                        schema_estrazione(data, k), u.id), valuta_per(k))
        for k in casi])
    if campo and res.stato == OK:
        for k in casi:  # a case without an answer found nothing
            coppie.setdefault(k["id"], (bool(k["atteso"][campo]), False))
        m = c.prec_rec(list(coppie.values()))
        res.metriche = m
        res.punteggio = m["f1"]
        res.intervallo = bootstrap(list(coppie.values()), lambda xs: c.prec_rec(list(xs))["f1"])
    return res


async def _chat(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    data = usi.casi("chat")
    rifiuti: dict[str, bool] = {}

    def valuta_per(caso: dict[str, Any]) -> Valuta:
        def valuta(text: str) -> tuple[float, bool | None, str | None]:
            got = c.leggi_json(text)
            if got is None:
                return 0.0, False, f"non JSON: {text[:200]}"
            risposta = got.get("risposta")
            if caso["atteso"] is None:
                ok = got.get("trovata") is False or c.uguale(None, risposta)
                rifiuti[caso["id"]] = ok
            else:
                ok = got.get("trovata") is not False and c.uguale(caso["atteso"], risposta)
            return (100.0 if ok else 0.0), True, None if ok else f"risposta: {risposta!r}"
        return valuta

    res = await _chiedi(ctx, u, modello, [
        (k["id"], _body(modello, data["istruzione"], f"Contesto:\n{_contesto(k, data)}\n\nDomanda: {k['domanda']}"),
         valuta_per(k)) for k in _limita(ctx, data["casi"])])
    res.metriche = {"domande_senza_risposta": sum(1 for k in _limita(ctx, data["casi"]) if k["atteso"] is None),
                    "rifiuti_giusti": sum(rifiuti.values())}
    return res


def _contesto(caso: dict[str, Any], data: dict[str, Any]) -> str:
    """The case's own context (large ones, for the hard questions: inline, or the name of one of the file's
    `contesti`), else the file's."""
    proprio = caso.get("contesto", data["contesto"])
    if isinstance(proprio, str):
        proprio = data["contesti"][proprio]
    return json.dumps(proprio, ensure_ascii=False, indent=1)


def _universo(*gruppi: Any) -> set[str]:
    out: set[str] = set()
    for g in gruppi:
        out |= {str(s).upper() for s in g or []}
    return out


async def _gruppi_notizie(ctx: Contesto) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Groups of ≥ MIN_TITOLI_PER_GRUPPO newest titles about one symbol (database, before fino_a)."""
    titoli = await ctx.fonte.notizie(ctx.fino_a, NOTIZIE_DAL_DB)
    by_sym: dict[str, list[dict[str, Any]]] = {}
    for t in titoli:
        if t.get("simboli"):
            by_sym.setdefault(str(t["simboli"][0]).upper(), []).append(t)
    out = []
    for sym, ts in by_sym.items():
        if len(ts) >= MIN_TITOLI_PER_GRUPPO:
            ts = ts[:TITOLI_PER_GRUPPO]
            out.append({"id": f"notizie-{sym}", "titoli": ts, "simboli": sorted(_universo(*(t["simboli"] for t in ts)))})
        if len(out) >= GRUPPI_DAL_DB:
            break
    return out, titoli


async def _riassunti(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    data = usi.casi("riassunti")
    gruppi, titoli = await _gruppi_notizie(ctx)
    universo = _universo(*(k["simboli"] for k in data["casi"]), *(t.get("simboli") for t in titoli))
    casi: list[dict[str, Any]] = []
    for k in data["casi"]:
        ingresso = json.dumps(k["dati"], ensure_ascii=False)
        casi.append({"id": k["id"], "testo": f"{k['richiesta']}\nDati:\n{ingresso}", "ingresso": ingresso,
                     "simboli": k["simboli"], "parole": k["parole"]})
    for g in gruppi:
        righe = "\n".join(f"- {t['titolo']} [{', '.join(t['simboli'])}]" for t in g["titoli"])
        casi.append({"id": g["id"], "testo": f"{data['istruzione_notizie']}\nNotizie:\n{righe}", "ingresso": righe,
                     "simboli": g["simboli"], "parole": list(PAROLE_GRUPPO)})
    conta = {"numeri_inventati": 0, "ticker_estranei": 0, "non_italiano": 0, "lunghezza_fuori": 0}

    def valuta_per(caso: dict[str, Any]) -> Valuta:
        def valuta(text: str) -> tuple[float, bool | None, str | None]:
            got = c.leggi_json(text)
            testo = got.get("riassunto") if got else None
            if not isinstance(testo, str):
                return 0.0, got is not None, f"manca il riassunto: {text[:200]}"
            inventati = c.numeri_inventati(testo, caso["ingresso"])
            estranei = c.ticker_estranei(testo, got.get("simboli") if isinstance(got.get("simboli"), list) else [],
                                         set(caso["simboli"]), universo)
            ita = c.italiano(testo)
            lo, hi = caso["parole"]
            lung = lo <= c.parole(testo) <= hi
            for key, bad in (("numeri_inventati", inventati), ("ticker_estranei", estranei),
                             ("non_italiano", not ita), ("lunghezza_fuori", not lung)):
                conta[key] += bool(bad)
            score = 35 * (not inventati) + 25 * (not estranei) + 25 * ita + 15 * lung
            nota = None if score == 100 else (f"numeri inventati {inventati}, ticker estranei {estranei}, "
                                              f"italiano {ita}, parole {c.parole(testo)}")
            return float(score), True, nota
        return valuta

    res = await _chiedi(ctx, u, modello, [(k["id"], _body(modello, data["istruzione"], k["testo"]), valuta_per(k))
                                          for k in _limita(ctx, casi)])
    res.metriche = conta
    return res


async def _traduzione(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    data = usi.casi("traduzione")
    casi = [{"id": k["id"], "testo": k["testo"], "termini": k["termini"]} for k in data["casi"]]
    for i, t in enumerate(await ctx.fonte.notizie(ctx.fino_a, NOTIZIE_DAL_DB)):
        if sum(1 for k in casi if k["id"].startswith("db-")) >= TRADUZIONI_DAL_DB:
            break
        lingua = str(t.get("lingua") or "").lower()
        if lingua.startswith("it") or not c.senza_italiano(t["titolo"]) or c.parole(t["titolo"]) < 4:
            continue
        tickers = [s for s in t.get("simboli") or [] if s and s in t["titolo"]]
        casi.append({"id": f"db-{i}", "testo": t["titolo"], "termini": tickers})

    def valuta_per(caso: dict[str, Any]) -> Valuta:
        def valuta(text: str) -> tuple[float, bool | None, str | None]:
            got = c.leggi_json(text)
            tr = got.get("traduzione") if got else None
            if not isinstance(tr, str) or not tr.strip():
                return 0.0, got is not None, f"manca la traduzione: {text[:200]}"
            ita = c.italiano(tr)
            persi = c.numeri_persi(caso["testo"], tr)
            inventati = c.numeri_inventati(tr, caso["testo"])
            ter = c.termini(tr, caso["termini"])
            score = 40 * ita + 30 * (not persi and not inventati) + 30 * ter
            nota = None if score == 100 else f"«{tr}»: italiano {ita}, numeri persi {persi}/inventati {inventati}, " \
                                             f"termini {ter:.0%}"
            return float(score), True, nota
        return valuta

    return await _chiedi(ctx, u, modello, [
        (k["id"], _body(modello, data["istruzione"], f"Testo da tradurre:\n{k['testo']}"), valuta_per(k))
        for k in _limita(ctx, casi)])


PAROLE_AL_SECONDO = 2.5  # the podcast's voice, about 150 words a minute


async def _podcast(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    from smtrading.podcast import narrazione
    from smtrading.podcast.copione import Fatti, Notizia
    from smtrading.podcast.edizioni import EDIZIONI

    data = usi.casi("podcast")
    durata = [0.0]
    accettate = [0, 0]

    def fatti(k: dict[str, Any]) -> Fatti:
        return Fatti(edizione=EDIZIONI[k["edizione"]], giorno=date(2026, 12, 10),
                     notizie=[Notizia(**n) for n in k["notizie"]])

    def valuta_per(f: Fatti) -> Valuta:
        def valuta(text: str) -> tuple[float, bool | None, str | None]:
            frasi = narrazione.valida(f, text)
            n = len(narrazione._items(f))
            if frasi is None:
                return 0.0, False, f"non JSON: {text[:200]}"
            ok = [x for x in frasi if x]
            accettate[0] += len(ok)
            accettate[1] += n
            durata[0] += sum(c.parole(x) for x in ok) / PAROLE_AL_SECONDO
            scarti = narrazione._scarti(f, text)
            nota = None if len(ok) == n else "; ".join(f"{k}: {v}" for k, v in sorted(scarti.items())) or "scartate"
            return 100 * len(ok) / n, True, nota
        return valuta

    reqs = []
    for k in _limita(ctx, data["casi"]):
        f = fatti(k)
        reqs.append((k["id"], narrazione._body(modello, f), valuta_per(f)))
    res = await _chiedi(ctx, u, modello, reqs)
    res.metriche = {"frasi_accettate": accettate[0], "frasi": accettate[1],
                    "durata_stimata_s": round(durata[0], 1)}
    return res


async def _notizie(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    """Against the gold set (`banco.oro`) when there is one, else (or with `notizie_salvate`) the old agreement."""
    gold = None if ctx.notizie_salvate else oro.carica(ctx.oro)
    if gold is None:
        return await _notizie_salvate(ctx, u, modello)
    return await _notizie_oro(ctx, u, modello, gold)


async def _notizie_oro(ctx: Contesto, u: Uso, modello: str, gold: dict[str, Any]) -> Risultato:
    """Every gold news item read as the job reads it, scored by `oro.valuta`; the saved cards only as a secondary
    agreement."""
    src = LocalLlm({"base_url": ctx.llm_url, "model": modello, "timeout_s": ctx.timeout_s, "lavoro": BANCO,
                    **ctx.llm_bus()}, ctx.http)
    res = Risultato(uso=u.id, modello=modello)
    letture: list[tuple[dict[str, Any], Any]] = []
    failures = 0
    for v in _limita(ctx, gold["voci"]):
        if ctx.stop_dopo and len(letture) == ctx.stop_dopo:  # the first K read: still in range?
            parziale = oro.valuta(letture, {})["casi"]
            if motivo := fuori_range(ctx, u, parziale):
                res.casi = parziale
                res.vram = ctx.vram.get(modello)
                res.metriche = {"versione_oro": gold.get("versione")}
                return _ferma(res, motivo)
        try:
            r = await ctx.fonte.leggi_notizia(src, v)
        except LlmUnavailable as e:
            failures += 1
            if failures >= STOP_AFTER_UNREACHABLE:
                res.stato, res.motivo = NON_RAGGIUNGIBILE, str(e)
                log.warning("modelli-valuta: %s not answering on notizie", modello)
                return res
            letture.append((v, None))
            continue
        failures = 0
        if modello not in ctx.vram and getattr(r, "seconds", None) is not None:
            ctx.vram[modello] = await src.vram_mib()
        letture.append((v, r))
    salvate = await ctx.fonte.schede_salvate([v["news_id"] for v, _ in letture])
    out = oro.valuta(letture, salvate)
    res.casi, res.punteggio, res.intervallo = out["casi"], out["punteggio"], out["intervallo"]
    res.metriche = {**out["metriche"], "versione_oro": gold.get("versione")}
    res.vram = ctx.vram.get(modello)
    return res


async def _notizie_salvate(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    """`newsllm.valuta` on the frozen sample: the score is the mean agreement on symbol, type, direction and grave
    with the stored cards (the current model's: agreement, not truth — only without a gold set)."""
    r = await ctx.fonte.notizie_classificate(ctx.http, modello, ctx.n or NOTIZIE_N, ctx.fino_a)
    acc = [r["accordo"][k]["pct"] for k in ("simbolo", "tipo", "direzione", "grave")]
    vals = [x for x in acc if x is not None]
    stato = NON_RAGGIUNGIBILE if r["risposte"]["non_raggiungibile"] else OK
    return Risultato(uso=u.id, modello=modello, stato=stato,
                     motivo="il modello ha smesso di rispondere" if stato != OK else None,
                     punteggio=round(statistics.fmean(vals), 1) if vals else None,
                     secondi={"primo": r["secondi"]["primo"], "mediana": r["secondi"]["mediana"]},
                     tok_s=r["token_al_secondo"]["generazione"], vram=r.get("vram"),
                     json_pct=r["risposte"]["json_validi_pct"],
                     metriche={"valuta": r, "nota": "accordo con le schede salvate dal modello attuale, non verità: "
                                                    "manca l'insieme d'oro (casi/notizie_oro.json)"})


# -- the other engines ---------------------------------------------------------------------------------------------


def _coseno(a: list[float], b: list[float]) -> float:
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=False)) / (na * nb) if na and nb else 0.0


async def _simili(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    data = usi.casi("simili")
    k = int(data["k"])
    prefisso = data.get("prefisso_domanda", {}).get(modello, "")
    res = Risultato(uso=u.id, modello=modello)
    docs = data["documenti"]
    vecs, secs = await motori.embedding(ctx, modello, [d["testo"] for d in docs])
    if modello not in ctx.vram:
        ctx.vram[modello] = await _vram(ctx, modello)
    res.metriche["secondi_corpus"] = round(secs, 2)
    mrr = []
    for q in _limita(ctx, data["domande"]):
        (qv,), qs = await motori.embedding(ctx, modello, [prefisso + q["testo"]])
        sims = [(_coseno(qv, v), -i) for i, v in enumerate(vecs)]
        order = [docs[-i]["id"] for _, i in sorted(sims, reverse=True)]
        rel = set(q["rilevanti"])
        rank = next((i for i, d in enumerate(order, 1) if d in rel), None)
        mrr.append(1 / rank if rank else 0.0)
        score = 100 * c.recall_at_k(order, rel, k)
        res.casi.append(Caso(q["id"], score, qs, nota=None if score == 100 else f"primi {k}: {order[:k]}"))
    res.metriche.update({"k": k, "mrr": round(statistics.fmean(mrr), 3) if mrr else None})
    res.vram = ctx.vram.get(modello)
    return res


async def _vram(ctx: Contesto, modello: str) -> dict[str, Any] | None:
    # with the bus: the PC's node card memory (None, «n.d.», when the node does not say); llama-swap's log is not read
    return await LocalLlm({"base_url": ctx.llm_url, "model": modello, "lavoro": BANCO, **ctx.llm_bus()},
                          ctx.http).vram_mib()


async def _voce(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    motori_voce = await motori.voce_motori(ctx)
    if modello not in motori_voce:
        raise NonDisponibile(f"motore «{modello}» non installato nel servizio voce (ci sono: "
                             f"{', '.join(motori_voce) or 'nessuno'})")
    res = Risultato(uso=u.id, modello=modello)
    per_minuto, wers = [], []
    for i, frase in enumerate(_limita(ctx, usi.casi("voce")["frasi"]), 1):
        audio, secs = await motori.parla(ctx, frase, modello)
        dur = motori.durata_wav(audio)
        per_minuto.append(secs / (dur / 60) if dur else None)
        score, nota = None, None
        if ctx.asr_url:
            testo, _ = await motori.trascrivi(ctx, audio, usi.ASR[0])
            w = c.wer(frase, testo)
            wers.append(w)
            score, nota = max(0.0, 100 * (1 - w)), None if w == 0 else f"trascritto: «{testo}»"
        res.casi.append(Caso(f"frase-{i}", score, secs, nota=nota))
    res.velocita = mediana(per_minuto)
    res.metriche = {"secondi_per_minuto_audio": res.velocita,
                    "wer_pct": round(100 * statistics.fmean(wers), 1) if wers else None,
                    "nota": None if wers else "WER non misurata: manca la trascrizione (--asr-url)"}
    return res


async def _audio_di_prova(ctx: Contesto) -> list[tuple[str, bytes]]:
    """The test sentences spoken once by the voice service's first engine (kept for every ASR model)."""
    if ctx.audio is None:
        motori_voce = await motori.voce_motori(ctx)
        if not motori_voce:
            raise NonDisponibile("il servizio voce non ha motori: niente audio di prova")
        frasi = usi.casi("voce")["frasi"]
        ctx.audio = [(f, (await motori.parla(ctx, f, motori_voce[0]))[0]) for f in frasi]
    return ctx.audio


async def _trascrizione(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    if not ctx.asr_url:
        await motori.trascrivi(ctx, b"")  # raises NonDisponibile with the reason
    try:
        audio = await _audio_di_prova(ctx)
    except (NonDisponibile, Irraggiungibile) as e:
        raise NonDisponibile(f"serve la voce per l'audio di prova: {e}") from None
    res = Risultato(uso=u.id, modello=modello)
    wers = []
    for i, (frase, wav) in enumerate(_limita(ctx, audio), 1):
        testo, secs = await motori.trascrivi(ctx, wav, modello)
        w = c.wer(frase, testo)
        wers.append(w)
        res.casi.append(Caso(f"frase-{i}", max(0.0, 100 * (1 - w)), secs,
                             nota=None if w == 0 else f"«{testo}»"))
    res.metriche = {"wer_pct": round(100 * statistics.fmean(wers), 1) if wers else None,
                    "nota": "via llama-swap: ogni modello ha il suo whisper-server; un whisper-server da solo usa "
                            "il modello con cui è stato avviato"}
    return res


async def _serie(ctx: Contesto, giorni: int) -> tuple[dict[str, list[float]], list[str]]:
    serie, senza = {}, []
    for s in ctx.simboli:
        closes = await ctx.fonte.barre(s, ctx.fino_a, giorni)
        if closes:
            serie[s] = closes
        else:
            senza.append(s)
    return serie, senza


async def _previsione(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    """Walk-forward: at each origin the model sees CONTESTO closes and predicts ORIZZONTE days; the score compares its
    mean absolute error with the naive forecast's on the same cases: 50 = as good as the naive, 100 = no error,
    0 = twice the naive's error or worse."""
    serie, senza = await _serie(ctx, CONTESTO + ORIGINI * PASSO + ORIZZONTE)
    casi = []
    for s, closes in serie.items():
        for o in range(ORIGINI):
            t = len(closes) - ORIZZONTE - o * PASSO
            if t < 30:
                continue
            casi.append((f"{s}-{o}", closes[max(0, t - CONTESTO):t], closes[t:t + ORIZZONTE]))
    casi = _limita(ctx, casi)
    if not casi:
        raise NonDisponibile(f"nessuna barra giornaliera prima di {ctx.fino_a.date()} per {', '.join(ctx.simboli)}")
    res = Risultato(uso=u.id, modello=modello)
    err, err_naive, mase, dirs = 0.0, 0.0, [], []
    for cid, ctxs, reali in casi:
        prev, secs = await motori.prevedi(ctx, modello, ctxs, ORIZZONTE)
        e, en = c.mae(reali, prev), c.mae(reali, [ctxs[-1]] * ORIZZONTE)
        err += e
        err_naive += en
        scala = statistics.fmean(abs(b - a) for a, b in itertools.pairwise(ctxs)) if len(ctxs) > 1 else 0
        if scala:
            mase.append(e / scala)
        if prev[-1] != ctxs[-1] and reali[-1] != ctxs[-1]:
            dirs.append((prev[-1] > ctxs[-1]) == (reali[-1] > ctxs[-1]))
        res.casi.append(Caso(cid, None, secs))
    rel = err / err_naive if err_naive else 1.0
    res.punteggio = round(max(0.0, min(100.0, 100 - 50 * rel)), 1)
    res.metriche = {"errore_rispetto_ingenuo": round(rel, 3), "mase": round(statistics.fmean(mase), 3) if mase else None,
                    "direzione_pct": round(100 * sum(dirs) / len(dirs), 1) if dirs else None,
                    "orizzonte_giorni": ORIZZONTE, "simboli_senza_dati": senza}
    return res


async def _visione(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    serie, senza = await _serie(ctx, grafici.FINESTRA + grafici.MEDIA - 1 + (FINESTRE - 1) * PASSO_FINESTRE)
    casi = []
    for s, closes in serie.items():
        for w in range(FINESTRE):
            end = len(closes) - w * PASSO_FINESTRE
            q = grafici.domande(closes[:end])
            if q:
                casi.append((f"{s}-{w}", *q))
    casi = _limita(ctx, casi)
    if not casi:
        raise NonDisponibile(f"nessun grafico: mancano le barre giornaliere prima di {ctx.fino_a.date()}")
    istruzione = ("Guardi il grafico di un titolo: la linea blu è il prezzo di chiusura giornaliero, la linea arancione "
                  "la sua media mobile a 20 giorni; il tempo va da sinistra a destra.")
    domanda = ("Rispondi con il JSON {\"tendenza\": \"sale\" se l'ultimo prezzo (a destra) è più alto del primo (a "
               "sinistra), altrimenti \"scende\"; \"rispetto_media\": \"sopra\" se alla fine (a destra) la linea blu "
               "è sopra quella arancione, altrimenti \"sotto\"}.")
    reqs = []
    for cid, prezzi, mm, atteso in casi:
        url = "data:image/png;base64," + base64.b64encode(grafici.disegna(prezzi, mm)).decode()
        body = _body(modello, istruzione, "")
        body["messages"][-1]["content"] = [{"type": "text", "text": domanda},
                                           {"type": "image_url", "image_url": {"url": url}}]

        def valuta(text: str, atteso: dict[str, Any] = atteso) -> tuple[float, bool | None, str | None]:
            got = c.leggi_json(text)
            score = c.estrazione(atteso, got)
            return score, got is not None, None if score == 100 else f"atteso {atteso}, risposta {text[:200]}"
        reqs.append((cid, body, valuta))
    res = await _chiedi(ctx, u, modello, reqs[:1])  # the first chart tells whether the model sees images
    if res.casi and res.casi[0].secondi is None:
        nota = res.casi[0].nota or ""
        if "HTTP" in nota:
            raise NonDisponibile(f"il modello non accetta immagini ({nota}): serve un modello con --mmproj")
        raise Irraggiungibile(nota)
    rest = await _chiedi(ctx, u, modello, reqs[1:])
    res.casi += rest.casi
    if rest.stato != OK:
        res.stato, res.motivo = rest.stato, rest.motivo
    res.metriche = {"simboli_senza_dati": senza}
    return res


PROVE: dict[str, Callable[[Contesto, Uso, str], Awaitable[Risultato]]] = {
    "notizie": _notizie, "riassunti": _riassunti, "documenti": _estrazione, "call_risultati": _estrazione,
    "sentiment": _estrazione, "chat": _chat, "traduzione": _traduzione, "podcast": _podcast,
    "banche_centrali": _estrazione, "dati_macro": _estrazione, "internal_dealing": _estrazione,
    "legami": _estrazione, "rumor": _estrazione, "iniezioni": _estrazione, "voce": _voce,
    "trascrizione": _trascrizione, "previsione": _previsione, "visione": _visione, "simili": _simili,
}


async def prova(ctx: Contesto, u: Uso, modello: str) -> Risultato:
    """One use on one model; a missing engine is a «non disponibile» row, one that stops answering «non
    raggiungibile», never an exception."""
    try:
        return await PROVE[u.id](ctx, u, modello)
    except NonDisponibile as e:
        return Risultato(uso=u.id, modello=modello, stato=NON_DISPONIBILE, motivo=str(e))
    except (Irraggiungibile, LlmUnavailable) as e:
        return Risultato(uso=u.id, modello=modello, stato=NON_RAGGIUNGIBILE, motivo=str(e))


def _nessuno(u: Uso, chiesti: bool) -> Risultato:
    if u.tipo == "visione" and not chiesti:
        why = ("nessun modello con le immagini in tools/windows/llm/config.yaml (serve un modello avviato con "
               "--mmproj); si può provare un modello di chat con --modello")
    elif chiesti:
        why = f"nessuno dei modelli chiesti è di tipo {u.tipo}"
    else:
        why = f"nessun candidato di tipo {u.tipo}"
    return Risultato(uso=u.id, modello="—", stato=NON_DISPONIBILE, motivo=why)


async def esegui(ctx: Contesto, scelti: list[Uso], modelli: list[str] | None,
                 emit: Callable[[dict[str, Any]], None] | None = None,
                 progress: Callable[[str, str], None] | None = None) -> list[dict[str, Any]]:
    """Every chosen use on its models (`modelli` None: every candidate of the use's kind), model by model; each
    row (`Risultato.as_dict`) given to `emit` as soon as it is done and returned."""
    piano: dict[str, list[Uso]] = {}
    out: list[dict[str, Any]] = []

    def push(r: Risultato) -> None:
        d = r.as_dict()
        out.append(d)
        if emit:
            emit(d)

    vuoti = []
    for u in scelti:
        mine = [m for m in (modelli if modelli is not None else usi.candidati(u.tipo)) if usi.ammesso(u, m)]
        if not mine:
            vuoti.append(_nessuno(u, modelli is not None))
        for m in mine:
            piano.setdefault(m, []).append(u)
    giu: dict[str, str] = {}
    for m, lista in piano.items():
        for u in lista:
            if progress:
                progress(m, u.id)
            if m in giu and u.tipo in ("llm", "visione", "embedding"):
                push(Risultato(uso=u.id, modello=m, stato=NON_RAGGIUNGIBILE, motivo=giu[m]))
                continue
            r = await prova(ctx, u, m)
            if r.stato == NON_RAGGIUNGIBILE and u.tipo in ("llm", "visione", "embedding"):
                giu[m] = r.motivo or "non risponde"
            push(r)
    for r in vuoti:
        push(r)
    return out

