"""One reading by the local model, in one of three queues (MODES), every news item without a row of the current
version, newest first:
- `giro`: the round of the new news (first seen in the last RECENT);
- `recupero`: the nightly arrears, older news never read (no current row);
- `ripasso` (spec 2026-12-10-notizie-ripasso-arricchito): older news already read by an older version (a current row
  of another version): the archive read again with the new prompt or model, after the arrears. Its rows never alert.

«Current» (`corrente`): the latest `ok` row of a news item. A new `ok` row takes the flag from the older one in the
same transaction; an error row never does, so a failed re-reading leaves the old reading in use. Each `ok` row also
gets the verified titles involved (`rules.verify_titoli`), the riassunto, and the news item's fact
(`fatti.assign`: the model asked only for the doubtful pairs). The provider's text (`news_testi`) goes into the
question, cut at `storico.dati.text_max()`.

Each news item: the question (`prompt.request_body`), the card (`prompt.parse_answer`), the symbol verified against
the provider's tags and the catalog (`rules.verify_symbol`; on an analyst's rating never the firm giving it,
`rules.rating_subject`), the rule (`rules.rule_grave`), one row committed. An answer that cannot be read is an
`errore` row (not asked again). The first failure to reach the model (PC off, timeout, rate limit) ends the batch at
once: the remaining news stay in the queue for the next one. Every request goes through the connector
(`datasources.gateway`: off = nothing done, rate limit, health, the river's pulse).

A reading whose Italian texts (motivo, riassunto) hold CJK characters (`prompt.foreign`, E9: «Un漏洞 su Coinbase»)
is asked once more with the reminder `prompt.ITALIAN_ONLY`; a second foreign answer, or one that cannot be read or is
refused, keeps the first reading with its foreign texts dropped (null). The model unreachable on the second asking
ends the batch as usual (the news item stays in the queue).

A news story told by several sources with the same headline is one `news_items` row (`title_key` is unique), so it is
read once."""

import dataclasses
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.flow import pulses
from smtrading.fontieu.cita import per_notizia
from smtrading.instruments.models import Instrument
from smtrading.newsllm import adesso, fatti, prompt, rules
from smtrading.newsllm.client import GpuOccupata, LlmRejected, LlmUnavailable, LocalLlm
from smtrading.newsllm.models import NewsClassification, NewsText
from smtrading.newsllm.settings import prepare, version_of
from smtrading.storico.dati import text_max
from smtrading.storico.dati_models import NewsRow
from smtrading.worker.jobstate import job_tick

Cita = Callable[[str, str, str | None], bool]  # does the text name this instrument (symbol, name)?
log = logging.getLogger(__name__)

RECENT = timedelta(hours=48)
MODES = ("giro", "recupero", "ripasso")
PULSE = {"giro": "nuove", "recupero": "recupero", "ripasso": "ripasso"}


@dataclass
class BatchResult:
    classified: int = 0
    errors: int = 0
    unreachable: bool = False
    error: str | None = None
    seconds: list[float] = field(default_factory=list)
    rows: list[int] = field(default_factory=list)  # ids of the new `ok` rows of a round (never of the night's)
    version: str | None = None
    mode: str = "giro"
    occupata: bool = False  # the turn on the card was given up (regista): the round stays due, the PC is fine


def _missing(version: str):
    return ~exists().where(NewsClassification.news_id == NewsRow.id, NewsClassification.version == version)


def _has_current():
    return exists().where(NewsClassification.news_id == NewsRow.id, NewsClassification.corrente.is_(True))


def _mode(mode: str | None, recent: bool | None) -> str:
    if mode is None:
        return "giro" if recent is None or recent else "recupero"
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode}")
    return mode


def _queue(version: str, mode: str, now: datetime) -> list:
    since = now - RECENT
    if mode == "giro":
        return [_missing(version), NewsRow.first_seen_at >= since]
    if mode == "recupero":
        return [_missing(version), NewsRow.first_seen_at < since, ~_has_current()]
    return [_missing(version), NewsRow.first_seen_at < since, _has_current()]


async def pending_news(session: AsyncSession, version: str, *, now: datetime, limit: int, mode: str | None = None,
                       recent: bool | None = None) -> list[NewsRow]:
    q = (select(NewsRow).where(*_queue(version, _mode(mode, recent), now))
         .order_by(NewsRow.published_at.desc(), NewsRow.id.desc()).limit(limit))
    return list((await session.scalars(q)).all())


async def _length(session: AsyncSession, version: str, mode: str, now: datetime) -> int:
    return int(await session.scalar(select(func.count()).select_from(NewsRow).where(
        *_queue(version, mode, now))) or 0)


async def queue_length(session: AsyncSession, version: str, now: datetime) -> int:
    return await _length(session, version, "giro", now)


async def backlog_length(session: AsyncSession, version: str, now: datetime) -> int:
    """The past news (older than RECENT) never read (no current row) nor tried in `version`: the arrears."""
    return await _length(session, version, "recupero", now)


async def ripasso_length(session: AsyncSession, version: str, now: datetime) -> int:
    """The past news read by an older version and not yet tried in `version`: the ripasso's work left."""
    return await _length(session, version, "ripasso", now)


async def _by_symbols(session: AsyncSession, symbols: list[str]) -> dict[str, str]:
    """The catalog's names of `symbols` (those it has)."""
    if not symbols:
        return {}
    rows = (await session.execute(select(Instrument.symbol, Instrument.name)
                                  .where(Instrument.symbol.in_(symbols)))).all()
    return {s: n for s, n in rows}


async def _by_base(session: AsyncSession, bases: list[str]) -> dict[str, str]:
    """The catalog's listings «BASE.<suffix>» of the bare tickers `bases` (the model's «OHLA» is OHLA.MC)."""
    bases = [b for b in bases if b and "." not in b]
    if not bases:
        return {}
    rows = (await session.execute(select(Instrument.symbol, Instrument.name).where(
        or_(*[Instrument.symbol.startswith(f"{b}.", autoescape=True) for b in bases])).limit(50))).all()
    return {s: n for s, n in rows}


async def _by_name_start(session: AsyncSession, words: list[str]) -> dict[str, str]:
    """The catalog's instruments whose name starts with one of `words` (lowercase)."""
    if not words:
        return {}
    rows = (await session.execute(select(Instrument.symbol, Instrument.name).where(
        or_(*[func.lower(Instrument.name).startswith(w, autoescape=True) for w in words])).limit(500))).all()
    return {s: n for s, n in rows}


async def _catalog(session: AsyncSession, symbol: str | None, tags: list[str],
                   others: tuple[str, ...] = ()) -> dict[str, str]:
    """The names of the model's candidate symbols (the principale and `others`, the titles involved) and of the
    provider's tags (`rules.verify_symbol`)."""
    cands = [c for s in (symbol, *others) for c in rules.candidates(s)]
    if not cands:
        return {}
    bases = [s.strip().upper() for s in (symbol, *others) if s and s.strip()]
    return {**await _by_base(session, bases),
            **await _by_symbols(session, cands + [t.strip().upper() for t in tags if t and t.strip()])}


async def _rated_company(session: AsyncSession, symbol: str, tags: list[str], title: str) -> str | None:
    """`symbol` unless it is the firm giving an analyst's rating (`rules.rating_subject`): then the company named
    after the rating verb (`rules.pick_subject`: a tag, else the catalog), or None."""
    tag_names = await _by_symbols(session, [t.strip().upper() for t in tags if t and t.strip()] + [symbol])
    subject = rules.rating_subject(title, symbol, tag_names.get(symbol))
    if subject is None:
        return symbol
    catalog = await _by_name_start(session, rules.name_words(subject))
    catalog.setdefault(symbol, tag_names.get(symbol) or "")
    tag_map: dict[str, str | None] = {t.strip().upper(): tag_names.get(t.strip().upper())
                                      for t in tags if t and t.strip()}
    return rules.pick_subject(subject, tag_map, catalog, firm=symbol)


def _cita(news: NewsRow) -> Cita:
    """The citation rule of the news item: only the European sources have their own (`fontieu.cita`)."""
    return per_notizia(news.provider, news.language)


async def _resolve(session: AsyncSession, card: prompt.Card, tags: list[str], title: str,
                   cita: Cita = rules.cited) -> tuple[str | None, dict[str, str]]:
    """(the verified principale, the catalog of the candidate symbols). The model's symbol verified on the headline
    (`rules.verify_symbol`); on an analyst's rating never the firm giving it (`_rated_company`); then the headline's
    subject (`rules.resolve_subject`, gold set of 11/12): the company rated after the verb, or the one the headline
    starts with, looked up in the catalog by name, brand and ticker — a wrong ticker of the model («Carter's» read
    CART) or a wrong tag kept by it («Cheniere Inks Expanded Enel LNG Deal» tagged ENEL.MI) does not decide."""
    catalog = await _catalog(session, card.simbolo, tags, tuple(t.simbolo for t in card.titoli))
    verified = rules.verify_symbol(card.simbolo, tags, title, catalog, cita)
    if verified and card.tipo == "giudizio_analisti":  # the bank giving the rating is never the subject
        verified = await _rated_company(session, verified, tags, title)
    if not card.simbolo:
        return verified, catalog
    first = re.match(r"\W*([A-Z][A-Z0-9.-]{1,9})\b", title)  # a ticker leading the headline («AMD unveils…»)
    companies: dict[str, str | None] = {
        **await _by_name_start(session, rules.lookup_words(title)),
        **await _by_symbols(session, rules.brand_symbols(title) + ([first.group(1)] if first else [])),
        **catalog}
    at_stake = card.grave or rules.rule_grave(title, card, card.simbolo)  # a reading that may alert
    subject = rules.resolve_subject(title, verified, card.simbolo, tags, companies, at_stake=at_stake)
    if cita is not rules.cited:  # the rating's company and the headline's lead pass the source's own rule too
        subject = next((s for s in (subject, verified) if s and cita(title, s, companies.get(s))), None)
    return subject, catalog


async def _store(sm: async_sessionmaker[AsyncSession], values: dict, *, news: NewsRow | None = None,
                 confirm: fatti.Confirm | None = None) -> int | None:
    """Inserts the row (a row of the same version already there: nothing). An `ok` row (`news` given) becomes the
    current one in the same transaction; then the news item gets its fact in a second, short one (the model may be
    asked about doubtful pairs: never inside the reading's transaction). A failed fact leaves the reading stored."""
    async with sm() as s:
        rid = await s.scalar(insert(NewsClassification).values(**values)
                             .on_conflict_do_nothing(constraint="uq_news_classifications_news_version")
                             .returning(NewsClassification.id))
        if rid is not None and news is not None:
            await s.execute(update(NewsClassification).where(
                NewsClassification.news_id == news.id, NewsClassification.corrente.is_(True),
                NewsClassification.id != rid).values(corrente=False))
            await s.execute(update(NewsClassification).where(NewsClassification.id == rid).values(corrente=True))
        await s.commit()
    if rid is not None and news is not None:
        try:
            async with sm() as s:
                await fatti.assign(s, news, values.get("simbolo"), confirm)
                await s.commit()
        except Exception:  # the fact is a grouping aid: the reading stands without it
            log.exception("news %s: fact not assigned", news.id)
    return rid


def _confirm(src: LocalLlm) -> fatti.Confirm:
    """The model's yes/no on a doubtful pair of headlines; None when it does not answer or answers badly."""
    async def ask(a: str, b: str) -> bool | None:
        try:
            text, _ = await src.chat(fatti.same_fact_body(src.model, a, b))
            return fatti.parse_same(text)
        except (LlmUnavailable, LlmRejected, ValueError, SMTError):
            return None
    return ask


async def _texts(session: AsyncSession, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    limit = text_max()
    rows = (await session.execute(select(NewsText.news_id, NewsText.testo).where(NewsText.news_id.in_(ids)))).all()
    return {i: t[:limit] for i, t in rows}


async def _in_italian(src: LocalLlm, news: NewsRow, tags: list[str], testo: str | None,
                      card: prompt.Card) -> prompt.Card:
    """E9: a card with CJK characters in its Italian texts, asked once more with the reminder; still foreign (or not
    readable, or refused): the first card without its foreign texts. LlmUnavailable / SMTError leave to the caller."""
    try:
        text, _ = await src.chat(prompt.request_body(src.model, news.title, tags, testo, italian_only=True))
        again = prompt.parse_answer(text)
    except (LlmRejected, ValueError):
        again = None
    if again is not None and not prompt.foreign(again):
        log.info("news %s: reading asked again in Italian (CJK characters in the first)", news.id)
        return again
    log.info("news %s: CJK characters in the Italian texts twice, dropped", news.id)
    return dataclasses.replace(card, riassunto="" if prompt.has_cjk(card.riassunto) else card.riassunto,
                               motivo="" if prompt.has_cjk(card.motivo) else card.motivo)


async def _read_one(sm, src: LocalLlm, news: NewsRow, version: str, out: BatchResult,
                    testo: str | None = None) -> None:
    """Asks and stores one news item; LlmUnavailable / SMTError leave to the caller."""
    tags = list(news.symbols or [])
    try:
        text, secs = await src.chat(prompt.request_body(src.model, news.title, tags, testo))
    except LlmRejected as e:
        if await src.serves_model() is not True:  # llama-swap does not serve the model: a config to fix
            raise src._fail(f"{e}: modello «{src.model}» non configurato in llama-swap") from None
        await _store(sm, {"news_id": news.id, "version": version, "model": src.model, "esito": "errore",
                          "errore": f"richiesta rifiutata dal modello ({e})"})
        out.errors += 1
        return
    base = {"news_id": news.id, "version": version, "model": src.model,
            "seconds": Decimal(str(round(secs, 2)))}
    out.seconds.append(secs)
    try:
        card = prompt.parse_answer(text)
    except ValueError as e:
        await _store(sm, {**base, "esito": "errore", "errore": f"risposta non valida: {e}"[:300]})
        out.errors += 1
        return
    if prompt.foreign(card):
        card = await _in_italian(src, news, tags, testo, card)
    async with sm() as s:
        verified, catalog = await _resolve(s, card, tags, news.title, _cita(news))
    titoli, dropped = rules.verify_titoli(card.titoli, verified, card.direzione, card.simbolo, tags,
                                          f"{news.title}\n{testo or ''}", catalog, _cita(news))
    rid = await _store(sm, {**base, "esito": "ok", "simbolo_modello": card.simbolo, "simbolo": verified,
                            "tipo": card.tipo, "direzione": card.direzione, "importanza": card.importanza,
                            "grave_modello": card.grave, "grave_regola": rules.rule_grave(news.title, card, verified),
                            "motivo": card.motivo or None, "riassunto": card.riassunto or None, "titoli": titoli,
                            "simboli": [t["simbolo"] for t in titoli], "titoli_scartati": dropped},
                       news=news, confirm=_confirm(src))
    if rid is not None:
        out.classified += 1
        if out.mode == "giro":
            out.rows.append(rid)


async def classify_batch(sm: async_sessionmaker[AsyncSession], redis, *, now: datetime, limit: int,
                         mode: str | None = None, recent: bool | None = None) -> BatchResult:
    """One batch of the queue `mode` (MODES; `recent` the older spelling: True giro, False recupero)."""
    out = BatchResult(mode=_mode(mode, recent))
    async with sm() as s:
        try:
            prep = await prepare(s, "classificazione")  # the connector with the model chosen for this job
        except SMTError:  # switched off: nothing to do, no call
            out.error = "spento"
            return out
        version = version_of(LocalLlm(prep.config, None).model)  # type: ignore[arg-type]
        if out.mode != "giro":  # the night's queues wait behind everything on the card (newsllm.regista)
            prep = dataclasses.replace(prep, config={**prep.config, "lavoro": out.mode})
        out.version = version
        news = await pending_news(s, version, mode=out.mode, now=now, limit=limit)
        texts = await _texts(s, [n.id for n in news])
        # the ripasso's record shows the whole archive left (this batch included), the others the batch
        total = await ripasso_length(s, version, now) if out.mode == "ripasso" else len(news)
    if not news:
        return out
    mode = PULSE[out.mode]  # the river's label
    lavoro = out.mode  # the panel «Adesso» (`adesso`): cleared below, whatever happens
    await adesso.inizia(redis, lavoro, totale=total)
    try:
        async with gateway.use_source(prep, sm, redis) as src:
            for n in news:
                try:
                    before = out.classified
                    await _read_one(sm, src, n, version, out, texts.get(n.id))  # type: ignore[arg-type]
                    if out.classified > before:  # the river lights the GPU while it works (Matteo 10/12)
                        await pulses.add(redis, pulses.NEWS_LLM, mode, n=out.classified - before)
                    await adesso.avanza(redis, lavoro, fatti=out.classified + out.errors)
                    await job_tick()  # a long round is not a frozen job («Salute del sistema»)
                except (LlmUnavailable, SMTError) as e:
                    out.occupata = isinstance(e, GpuOccupata)
                    out.unreachable = isinstance(e, LlmUnavailable) and not out.occupata
                    out.error = str(getattr(e, "message", None) or e)[:300]
                    log.info("local model: %s; %d news left for the next round", out.error,
                             len(news) - out.classified - out.errors)
                    break
    except SMTError as e:  # never expected (failures are caught above): the batch ends quietly
        out.error = str(e.message)[:300]
    finally:
        await adesso.finisci(redis, lavoro)
    if out.unreachable:  # a stop for another reason (rate limit) is not «non raggiungibile» on the river
        await pulses.add(redis, pulses.NEWS_LLM, mode, ok=False)
    return out
