"""One reading by the local model: a round of the new news (`recent=True`: first seen in the last RECENT, newest
first) or a batch of the nightly backfill (`recent=False`: the older ones, newest first), every news item without a
row of the current version.

Each news item: the question (`prompt.request_body`), the card (`prompt.parse_answer`), the symbol verified against
the provider's tags and the catalog (`rules.verify_symbol`; on an analyst's rating never the firm giving it,
`rules.rating_subject`), the rule (`rules.rule_grave`), one row committed. An answer that cannot be read is an
`errore` row (not asked again). The first failure to reach the model (PC off, timeout, rate limit) ends the batch at
once: the remaining news stay in the queue for the next one. Every request goes through the connector
(`datasources.gateway`: off = nothing done, rate limit, health, the river's pulse).

A news story told by several sources with the same headline is one `news_items` row (`title_key` is unique), so it is
read once."""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.flow import pulses
from smtrading.instruments.models import Instrument
from smtrading.newsllm import adesso, prompt, rules
from smtrading.newsllm.client import LlmRejected, LlmUnavailable, LocalLlm
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import prepare, version_of
from smtrading.storico.dati_models import NewsRow
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

RECENT = timedelta(hours=48)


@dataclass
class BatchResult:
    classified: int = 0
    errors: int = 0
    unreachable: bool = False
    error: str | None = None
    seconds: list[float] = field(default_factory=list)
    rows: list[int] = field(default_factory=list)  # ids of the new `ok` rows
    version: str | None = None


def _missing(version: str):
    return ~exists().where(NewsClassification.news_id == NewsRow.id, NewsClassification.version == version)


async def pending_news(session: AsyncSession, version: str, *, recent: bool, now: datetime,
                       limit: int) -> list[NewsRow]:
    since = now - RECENT
    window = NewsRow.first_seen_at >= since if recent else NewsRow.first_seen_at < since
    q = (select(NewsRow).where(_missing(version), window)
         .order_by(NewsRow.published_at.desc(), NewsRow.id.desc()).limit(limit))
    return list((await session.scalars(q)).all())


async def queue_length(session: AsyncSession, version: str, now: datetime) -> int:
    return int(await session.scalar(select(func.count()).select_from(NewsRow).where(
        _missing(version), NewsRow.first_seen_at >= now - RECENT)) or 0)


async def backlog_length(session: AsyncSession, version: str, now: datetime) -> int:
    """The past news (older than RECENT) still without a row of `version`: the backfill's work left."""
    return int(await session.scalar(select(func.count()).select_from(NewsRow).where(
        _missing(version), NewsRow.first_seen_at < now - RECENT)) or 0)


async def _catalog(session: AsyncSession, symbol: str | None, tags: list[str]) -> dict[str, str]:
    """The names of the model's candidate symbols and of the provider's tags (`rules.verify_symbol`)."""
    cands = rules.candidates(symbol)
    if not cands:
        return {}
    cands += [t.strip().upper() for t in tags if t and t.strip()]
    rows = (await session.execute(select(Instrument.symbol, Instrument.name)
                                  .where(Instrument.symbol.in_(cands)))).all()
    return {s: n for s, n in rows}


async def _names(session: AsyncSession, symbols: list[str]) -> dict[str, str]:
    if not symbols:
        return {}
    rows = (await session.execute(select(Instrument.symbol, Instrument.name)
                                  .where(Instrument.symbol.in_(symbols)))).all()
    return {s: n for s, n in rows}


async def _rated_company(session: AsyncSession, symbol: str, tags: list[str], title: str) -> str | None:
    """`symbol` unless it is the firm giving an analyst's rating (`rules.rating_subject`): then the company named
    after the rating verb (`rules.pick_subject`: a tag, else the catalog), or None."""
    tag_names = await _names(session, [t.strip().upper() for t in tags if t and t.strip()] + [symbol])
    subject = rules.rating_subject(title, symbol, tag_names.get(symbol))
    if subject is None:
        return symbol
    words = rules.name_words(subject)
    catalog: dict[str, str] = {}
    if words:
        rows = (await session.execute(select(Instrument.symbol, Instrument.name).where(
            or_(*[func.lower(Instrument.name).startswith(w, autoescape=True) for w in words])).limit(500))).all()
        catalog = {s: n for s, n in rows}
    catalog.setdefault(symbol, tag_names.get(symbol) or "")
    tag_map: dict[str, str | None] = {t.strip().upper(): tag_names.get(t.strip().upper())
                                      for t in tags if t and t.strip()}
    return rules.pick_subject(subject, tag_map, catalog, firm=symbol)


async def _store(sm: async_sessionmaker[AsyncSession], values: dict) -> int | None:
    async with sm() as s:
        rid = await s.scalar(insert(NewsClassification).values(**values)
                             .on_conflict_do_nothing(constraint="uq_news_classifications_news_version")
                             .returning(NewsClassification.id))
        await s.commit()
        return rid


async def _read_one(sm, src: LocalLlm, news: NewsRow, version: str, out: BatchResult) -> None:
    """Asks and stores one news item; LlmUnavailable / SMTError leave to the caller."""
    tags = list(news.symbols or [])
    try:
        text, secs = await src.chat(prompt.request_body(src.model, news.title, tags))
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
    async with sm() as s:
        catalog = await _catalog(s, card.simbolo, tags)
        verified = rules.verify_symbol(card.simbolo, tags, news.title, catalog)
        if verified and card.tipo == "giudizio_analisti":  # the bank giving the rating is never the subject
            verified = await _rated_company(s, verified, tags, news.title)
    rid = await _store(sm, {**base, "esito": "ok", "simbolo_modello": card.simbolo, "simbolo": verified,
                            "tipo": card.tipo, "direzione": card.direzione, "importanza": card.importanza,
                            "grave_modello": card.grave, "grave_regola": rules.rule_grave(news.title, card, verified),
                            "motivo": card.motivo or None})
    if rid is not None:
        out.classified += 1
        out.rows.append(rid)


async def classify_batch(sm: async_sessionmaker[AsyncSession], redis, *, recent: bool, now: datetime,
                         limit: int) -> BatchResult:
    out = BatchResult()
    async with sm() as s:
        try:
            prep = await prepare(s, "classificazione")  # the connector with the model chosen for this job
        except SMTError:  # switched off: nothing to do, no call
            out.error = "spento"
            return out
        version = version_of(LocalLlm(prep.config, None).model)  # type: ignore[arg-type]
        out.version = version
        news = await pending_news(s, version, recent=recent, now=now, limit=limit)
    if not news:
        return out
    mode = "nuove" if recent else "recupero"  # the river's label
    lavoro = "giro" if recent else "recupero"  # the panel «Adesso» (`adesso`): cleared below, whatever happens
    await adesso.inizia(redis, lavoro, totale=len(news))
    try:
        async with gateway.use_source(prep, sm, redis) as src:
            for n in news:
                try:
                    before = out.classified
                    await _read_one(sm, src, n, version, out)  # type: ignore[arg-type]
                    if out.classified > before:  # the river lights the GPU while it works (Matteo 10/12)
                        await pulses.add(redis, pulses.NEWS_LLM, mode, n=out.classified - before)
                    await adesso.avanza(redis, lavoro, fatti=out.classified + out.errors)
                    await job_tick()  # a long round is not a frozen job («Salute del sistema»)
                except (LlmUnavailable, SMTError) as e:
                    out.unreachable = isinstance(e, LlmUnavailable)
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
