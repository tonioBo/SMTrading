"""The evaluation of candidate models for the news classification (owner's request of 10/12, the 16 GB card):
`python -m smtrading.cli newsllm-valuta --modello qwen3-14b [--modello …] | --tutti [--n 200] [--gravi 50]
[--fino-a ISO]`.

A fixed sample of news already classified: their current reading (`corrente`, whatever its version: after the prompt
r3 bump the 4B's r2 readings stay the term of comparison) or a row of the current version: the `n` newest `ok`
rows published before `fino_a` (default now; printed in the report, so the same sample can be asked again later),
plus up to `gravi` older grave ones (model or rule) before the same moment, so that «grave» — the field the
sentinel's alerts depend on, and rare — has enough cases. The SAME sample goes to every model asked, one model after
the other. Each headline is asked of the candidate exactly as the job asks it (`prompt.request_body`, through
`client.without_thinking`), the answer read as the job reads it (`prompt.parse_answer`, the symbol verified with
`rules.verify_symbol` and the analysts' rule, `rules.rule_grave`), and compared with the stored card.

NOTHING IS WRITTEN: the database is only read (one session, rolled back), the model is called directly (not through the
connector's gateway: no health, rate-limit count or river pulse is recorded; it works with the master switch off
too). llama-swap holds one model at a time: while the evaluation runs, a classification round of the job swaps the
model in and out (a few seconds each time, more for the big ones), nothing worse.

Per model (JSON): modello, campione {n, gravi_in_piu, fino_a, versione_confronto, lette}, risposte {totale,
json_validi, json_validi_pct, errori, non_raggiungibile}, secondi {media, mediana, media_senza_il_primo, primo (with
the model's load), massimo}, token_al_secondo {generazione, prompt} (llama-server's `timings`, medians), vram
(llama-swap's log after the load: MiB of model, KV, compute, totale, strati; null when not readable), accordo
{simbolo_modello, simbolo, tipo, direzione, importanza, grave_modello, grave: {uguali, su, pct}}, grave {entrambi,
solo_attuale, solo_candidato, nessuno}, disaccordi_grave [{news_id, titolo, etichette, pubblicata, attuale {…},
candidato {…}}], errori_esempi [..]. `confronto(reports)`: one row per model for the table."""

import logging
import statistics
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.banco.misure import arrotonda as _round
from smtrading.banco.misure import mediana as _median
from smtrading.banco.misure import numero as _num
from smtrading.banco.misure import pct as _pct
from smtrading.newsllm import classify, client, prompt, regista, rules, settings
from smtrading.newsllm.client import LlmRejected, LlmUnavailable, LocalLlm
from smtrading.newsllm.models import NewsClassification
from smtrading.storico.dati_models import NewsRow

log = logging.getLogger(__name__)

MAX_N = 2000
MIN_TIMEOUT_S = 600.0  # the first question loads the model: up to 35 GB from the SSD, far longer than the job's 60 s
STOP_AFTER_UNREACHABLE = 3
FIELDS = ("simbolo_modello", "simbolo", "tipo", "direzione", "importanza", "grave_modello", "grave")


@dataclass
class Reading:
    """One headline read by the candidate (None fields: no valid answer)."""
    ok: bool
    seconds: float | None = None
    simbolo_modello: str | None = None
    simbolo: str | None = None
    tipo: str | None = None
    direzione: str | None = None
    importanza: int | None = None
    grave_modello: bool | None = None
    grave_regola: bool | None = None
    motivo: str | None = None
    errore: str | None = None
    tok_s: float | None = None
    prompt_tok_s: float | None = None

    @property
    def grave(self) -> bool:
        return bool(self.grave_modello or self.grave_regola)


@dataclass
class Report:
    model: str
    version: str
    fino_a: datetime
    n: int
    gravi_in_piu: int
    rows: list[tuple[NewsClassification, NewsRow, Reading]] = field(default_factory=list)
    unreachable: bool = False
    vram: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        answered = [r for _, _, r in self.rows if r.ok or r.seconds is not None]
        valid = [(c, n, r) for c, n, r in self.rows if r.ok]
        secs = [r.seconds for _, _, r in self.rows if r.seconds is not None]
        agree: dict[str, Any] = {}
        for f in FIELDS:
            same = sum(1 for c, _, r in valid if _stored(c, f) == getattr(r, f))
            agree[f] = {"uguali": same, "su": len(valid), "pct": _pct(same, len(valid))}
        both = sum(1 for c, _, r in valid if _stored(c, "grave") and r.grave)
        only_cur = sum(1 for c, _, r in valid if _stored(c, "grave") and not r.grave)
        only_new = sum(1 for c, _, r in valid if not _stored(c, "grave") and r.grave)
        return {
            "modello": self.model,
            "campione": {"n": self.n, "gravi_in_piu": self.gravi_in_piu, "fino_a": self.fino_a.isoformat(),
                         "versione_confronto": self.version, "lette": len(self.rows)},
            "risposte": {"totale": len(self.rows), "json_validi": len(valid),
                         "json_validi_pct": _pct(len(valid), len(answered)),
                         "errori": sum(1 for _, _, r in self.rows if not r.ok),
                         "non_raggiungibile": self.unreachable},
            "secondi": {"media": _round(statistics.fmean(secs)) if secs else None,
                        "mediana": _round(statistics.median(secs)) if secs else None,
                        "media_senza_il_primo": _round(statistics.fmean(secs[1:])) if len(secs) > 1 else None,
                        "primo": _round(secs[0]) if secs else None, "massimo": _round(max(secs)) if secs else None},
            "token_al_secondo": {"generazione": _median([r.tok_s for _, _, r in self.rows]),
                                 "prompt": _median([r.prompt_tok_s for _, _, r in self.rows])},
            "vram": self.vram,
            "accordo": agree,
            "grave": {"entrambi": both, "solo_attuale": only_cur, "solo_candidato": only_new,
                      "nessuno": len(valid) - both - only_cur - only_new},
            "disaccordi_grave": [_disagreement(c, n, r) for c, n, r in valid
                                 if _stored(c, "grave") != r.grave],
            "errori_esempi": [{"news_id": n.id, "titolo": n.title, "errore": r.errore}
                              for _, n, r in self.rows if not r.ok][:10],
        }


def _stored(c: NewsClassification, f: str) -> Any:
    if f == "grave":
        return bool(c.grave_modello or c.grave_regola)
    return getattr(c, f)


def _card(c: NewsClassification | Reading) -> dict[str, Any]:
    return {"simbolo": c.simbolo, "tipo": c.tipo, "direzione": c.direzione, "importanza": c.importanza,
            "grave_modello": c.grave_modello, "grave_regola": c.grave_regola, "motivo": c.motivo}


def _disagreement(c: NewsClassification, n: NewsRow, r: Reading) -> dict[str, Any]:
    return {"news_id": n.id, "titolo": n.title, "etichette": list(n.symbols or []),
            "pubblicata": n.published_at.isoformat() if n.published_at else None,
            "attuale": _card(c), "candidato": _card(r)}


async def sample(session: AsyncSession, version: str, fino_a: datetime, n: int,
                 gravi: int) -> list[tuple[NewsClassification, NewsRow]]:
    """The n newest current `ok` rows (or of `version`) published before `fino_a`, then up to `gravi` older grave
    ones."""
    base = (select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
            .where(or_(NewsClassification.corrente.is_(True), NewsClassification.version == version),
                   NewsClassification.esito == "ok",
                   NewsRow.published_at < fino_a)
            .order_by(NewsRow.published_at.desc(), NewsClassification.id.desc()))
    rows = [(c, r) for c, r in (await session.execute(base.limit(n))).all()]
    if gravi > 0:
        seen = {c.id for c, _ in rows}
        grave = or_(NewsClassification.grave_modello.is_(True), NewsClassification.grave_regola.is_(True))
        extra = (await session.execute(base.where(grave, NewsClassification.id.not_in(seen) if seen else true())
                                       .limit(gravi))).all()
        rows += [(c, r) for c, r in extra]
    return rows


async def read_one(session: AsyncSession, src: LocalLlm, news: NewsRow, *, testo: str | None = None,
                   testo_dato: bool = False) -> Reading:
    """The candidate's card of one headline, as `classify._read_one` makes it (with the provider's text), without
    storing it. `testo_dato`: use `testo` as the provider's text (the «banco»'s gold set brings its own) instead of
    reading it."""
    tags = list(news.symbols or [])
    if not testo_dato:
        testo = (await classify._texts(session, [news.id])).get(news.id)
    try:
        text, secs, timings = await src.chat_timed(prompt.request_body(src.model, news.title, tags, testo))
    except LlmRejected as e:
        return Reading(ok=False, errore=f"richiesta rifiutata ({e})")
    try:
        card = prompt.parse_answer(text)
    except ValueError as e:
        return Reading(ok=False, seconds=secs, errore=f"risposta non valida: {e}: {text[:200]}",
                       tok_s=_num(timings.get("predicted_per_second")),
                       prompt_tok_s=_num(timings.get("prompt_per_second")))
    catalog = await classify._catalog(session, card.simbolo, tags)
    verified = rules.verify_symbol(card.simbolo, tags, news.title, catalog, classify._cita(news))
    if verified and card.tipo == "giudizio_analisti":
        verified = await classify._rated_company(session, verified, tags, news.title)
    return Reading(ok=True, seconds=secs, simbolo_modello=card.simbolo, simbolo=verified, tipo=card.tipo,
                   direzione=card.direzione, importanza=card.importanza, grave_modello=card.grave,
                   grave_regola=rules.rule_grave(news.title, card, verified), motivo=card.motivo or None,
                   tok_s=_num(timings.get("predicted_per_second")),
                   prompt_tok_s=_num(timings.get("prompt_per_second")))


async def evaluate(session: AsyncSession, http: httpx.AsyncClient, model: str, *, n: int, gravi: int,
                   fino_a: datetime, progress: Callable[[int, int], None] | None = None,
                   rows: list[tuple[NewsClassification, NewsRow]] | None = None,
                   mesh: Any = None) -> Report:
    """Reads the sample (`rows`, else taken here) with `model` and compares; the session is only read (the caller
    rolls it back, after reading the report: the rows are the session's)."""
    if model not in client.MODELS:
        raise ValueError(f"modello non previsto: {model} (uno fra {', '.join(client.MODELS)})")
    n = max(1, min(n, MAX_N))
    gravi = max(0, min(gravi, MAX_N))
    version = await settings.current_version(session)
    base_url, _, timeout_s = await settings.model_config(session)
    src = LocalLlm({"base_url": base_url, "model": model, "timeout_s": max(timeout_s, MIN_TIMEOUT_S),
                    "lavoro": regista.BANCO,
                    # the bus with the bench's lease (`smmesh.banco`), only the node; None: llama-swap as before
                    **({"smmesh": mesh.as_config()} if mesh is not None else {})}, http)
    if rows is None:
        rows = await sample(session, version, fino_a, n, gravi)
    versions = sorted({c.version for c, _ in rows})
    report = Report(model=model, version=", ".join(versions) or version, fino_a=fino_a, n=n, gravi_in_piu=max(0, len(rows) - n))
    failures = 0
    for i, (c, news) in enumerate(rows, 1):
        try:
            r = await read_one(session, src, news)
        except LlmUnavailable as e:
            failures += 1
            r = Reading(ok=False, errore=str(e))
            if failures >= STOP_AFTER_UNREACHABLE:
                report.rows.append((c, news, r))
                report.unreachable = True
                log.warning("newsllm-valuta: %s not answering, stopped after %d news", model, i)
                break
        else:
            failures = 0
            if report.vram is None and r.seconds is not None:  # loaded now: what it took on the GPU
                report.vram = await src.vram_mib()
        report.rows.append((c, news, r))
        if progress:
            progress(i, len(rows))
    return report


async def evaluate_many(session: AsyncSession, http: httpx.AsyncClient, models: list[str], *, n: int, gravi: int,
                        fino_a: datetime, progress: Callable[[str, int, int], None] | None = None,
                        emit: Callable[[dict[str, Any]], None] | None = None,
                        mesh: Any = None) -> list[dict[str, Any]]:
    """Every model in turn on the same sample; each model's report (`Report.as_dict`) given to `emit` as soon as it is
    done (a crash later keeps what was done) and returned. ValueError on a model not in the whitelist, before any
    request."""
    unknown = [m for m in models if m not in client.MODELS]
    if unknown:
        raise ValueError(f"modelli non previsti: {', '.join(unknown)} (uno fra {', '.join(client.MODELS)})")
    n, gravi = max(1, min(n, MAX_N)), max(0, min(gravi, MAX_N))
    rows = await sample(session, await settings.current_version(session), fino_a, n, gravi)
    out = []
    for model in models:
        report = await evaluate(session, http, model, n=n, gravi=gravi, fino_a=fino_a, rows=rows, mesh=mesh,
                                progress=(lambda i, t, m=model: progress(m, i, t)) if progress else None)
        d = report.as_dict()
        out.append(d)
        if emit:
            emit(d)
    return out


def confronto(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per model: the numbers to choose by."""
    rows = []
    for r in reports:
        acc = r["accordo"]
        rows.append({
            "modello": r["modello"], "json_validi_pct": r["risposte"]["json_validi_pct"],
            "errori": r["risposte"]["errori"], "non_raggiungibile": r["risposte"]["non_raggiungibile"],
            **{f"accordo_{k}_pct": acc[k]["pct"] for k in ("simbolo", "tipo", "direzione", "importanza", "grave")},
            "grave_solo_attuale": r["grave"]["solo_attuale"], "grave_solo_candidato": r["grave"]["solo_candidato"],
            "secondi_per_notizia": r["secondi"]["media_senza_il_primo"] or r["secondi"]["media"],
            "caricamento_s": r["secondi"]["primo"],
            "token_al_secondo": r["token_al_secondo"]["generazione"],
            "vram_mib": (r["vram"] or {}).get("totale"), "strati_gpu": (r["vram"] or {}).get("strati")})
    return rows


def tabella(rows: list[dict[str, Any]]) -> str:
    """The comparison as a plain text table (stderr / Telegram)."""
    cols = (("modello", "modello"), ("json_validi_pct", "JSON%"), ("accordo_simbolo_pct", "simb%"),
            ("accordo_tipo_pct", "tipo%"), ("accordo_direzione_pct", "dir%"), ("accordo_grave_pct", "grave%"),
            ("grave_solo_attuale", "g-att"), ("grave_solo_candidato", "g-cand"), ("secondi_per_notizia", "s/not"),
            ("token_al_secondo", "tok/s"), ("vram_mib", "VRAM"), ("caricamento_s", "car.s"))
    # «n.d.»: a VRAM nobody could read (with the bus: the node does not expose it, llama-swap's log is not read)
    cells = [[h for _, h in cols]] + [["n.d." if r.get(k) is None and k == "vram_mib" else "—" if r.get(k) is None
                                       else str(r[k]) for k, _ in cols] for r in rows]
    widths = [max(len(c[i]) for c in cells) for i in range(len(cols))]
    return "\n".join("  ".join(c[i].ljust(widths[i]) for i in range(len(cols))) for c in cells)
