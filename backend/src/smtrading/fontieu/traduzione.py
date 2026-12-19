"""The local model's preparation of the European news (lavoro `fonti_eu`): the items of the last RECENT not read
yet, newest first, one question each (`prompt`): the headline and summary in Italian and the titles of interest
named (an Italian item is not asked: nothing to translate, its titles linked at the collection). The proposed symbols that pass `prompt.verifica` are added to the item's `news_items.symbols` (so the
classification and the sentinel see them as tags). The reading is kept in Redis (TRAD_KEY, TRAD_TTL_S: it can be
made again, no table); an answer that cannot be read is kept as `errore` for ERROR_TTL_S (not asked again at every
step). Through the `local_llm` connector with the job's model (off: nothing; rate limit, health, the river's pulse).
The first failure to reach the model ends the batch: the rest waits for the next step.

Without a model chosen for `fonti_eu` nothing is asked (`modello non scelto`): never another job's model."""

import dataclasses
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import gateway
from smtrading.fontieu import prompt, simboli
from smtrading.fontieu import settings as fs
from smtrading.fontieu.raccolta import NON_TRADOTTA, PROVIDER, SUMMARY_KEY
from smtrading.newsllm import adesso
from smtrading.newsllm.client import GpuOccupata, LlmRejected, LlmUnavailable
from smtrading.newsllm.settings import CONNECTOR
from smtrading.storico.dati_models import NewsRow
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

RECENT = timedelta(hours=48)
SCAN = 300
TRAD_KEY = "fontieu:trad:"
TRAD_TTL_S = 30 * 24 * 3600
ERROR_TTL_S = 24 * 3600
LAVORO = "fonti_eu"  # the panel «Adesso»


@dataclass
class Esito:
    tradotte: int = 0
    errori: int = 0
    unreachable: bool = False
    error: str | None = None
    seconds: list[float] = field(default_factory=list)


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


async def lettura(redis: Any, news_id: int) -> dict[str, Any] | None:
    raw = await redis.get(f"{TRAD_KEY}{news_id}")
    if not raw:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


async def letture(redis: Any, ids: list[int]) -> dict[int, dict[str, Any]]:
    """news id → its reading (ok or errore), for the ids that have one."""
    if not ids or redis is None:
        return {}
    raws = await redis.mget([f"{TRAD_KEY}{i}" for i in ids])
    out: dict[int, dict[str, Any]] = {}
    for i, raw in zip(ids, raws, strict=True):
        if raw:
            try:
                v = json.loads(raw)
            except ValueError:
                continue
            if isinstance(v, dict):
                out[i] = v
    return out


async def pending(session: AsyncSession, redis: Any, now: datetime, limit: int) -> list[NewsRow]:
    rows = list((await session.scalars(
        select(NewsRow).where(NewsRow.provider == PROVIDER, NewsRow.first_seen_at >= now - RECENT,
                              NewsRow.language.is_distinct_from(NON_TRADOTTA))
        .order_by(NewsRow.published_at.desc(), NewsRow.id.desc()).limit(SCAN))).all())
    done = await letture(redis, [r.id for r in rows])
    return [r for r in rows if r.id not in done][:limit]


async def queue_length(session: AsyncSession, redis: Any, now: datetime) -> int:
    return len(await pending(session, redis, now, SCAN))


_ADD_SYMBOLS = text("""
UPDATE news_items SET symbols = ARRAY(SELECT DISTINCT s FROM unnest(symbols || CAST(:syms AS varchar[])) s ORDER BY s)
WHERE id = :id
""")


async def _one(sm, redis, src, n: NewsRow, model: str, cands: dict[str, str], now: datetime, out: Esito) -> None:
    summary = (await redis.get(f"{SUMMARY_KEY}{n.id}"))
    summary = summary.decode() if isinstance(summary, bytes) else summary
    base = {"modello": model, "versione": f"{prompt.PROMPT_VERSION}|{model}", "tradotta_at": _iso(now)}
    try:
        answer, secs = await src.chat(prompt.request_body(model, n.title, summary, n.language, cands))
    except LlmRejected as e:
        await redis.set(f"{TRAD_KEY}{n.id}", json.dumps({**base, "esito": "errore",
                                                          "errore": f"richiesta rifiutata ({e})"}), ex=ERROR_TTL_S)
        out.errori += 1
        return
    out.seconds.append(secs)
    try:
        r = prompt.parse_answer(answer)
    except ValueError as e:
        await redis.set(f"{TRAD_KEY}{n.id}", json.dumps({**base, "esito": "errore",
                                                          "errore": f"risposta non valida: {e}"[:200]}),
                        ex=ERROR_TTL_S)
        out.errori += 1
        return
    verified = prompt.verifica(r.simboli, n.title, summary, cands, n.language)
    new = [s for s in verified if s not in (n.symbols or [])]
    if new:
        async with sm() as s:
            await s.execute(_ADD_SYMBOLS, {"id": n.id, "syms": new})
            await s.commit()
    await redis.set(f"{TRAD_KEY}{n.id}", json.dumps({
        **base, "esito": "ok", "titolo_it": r.titolo_it, "sommario_it": r.sommario_it,
        "simboli_modello": r.simboli, "simboli": verified, "secondi": round(secs, 2)}), ex=TRAD_TTL_S)
    out.tradotte += 1


async def traduci(sm: async_sessionmaker[AsyncSession], redis: Any, *, now: datetime, limit: int) -> Esito:
    out = Esito()
    async with sm() as s:
        model = await fs.model(s)
        if model is None:
            out.error = "modello non scelto"
            return out
        try:
            prep = await gateway.prepare_source(s, CONNECTOR)
        except SMTError:
            out.error = "modello locale spento"
            return out
        prep = dataclasses.replace(prep, config={**(prep.config or {}), "model": model, "lavoro": LAVORO})
        news = await pending(s, redis, now, limit)
        if not news:
            return out
        cands = await simboli.interesse(s, now)
    await adesso.inizia(redis, LAVORO, totale=len(news))
    try:
        async with gateway.use_source(prep, sm, redis) as src:
            for n in news:
                try:
                    await _one(sm, redis, src, n, model, cands, now, out)
                    await adesso.avanza(redis, LAVORO, fatti=out.tradotte + out.errori)
                    await job_tick()
                except (LlmUnavailable, SMTError) as e:
                    out.unreachable = isinstance(e, LlmUnavailable) and not isinstance(e, GpuOccupata)
                    out.error = str(getattr(e, "message", None) or e)[:300]
                    break
    except SMTError as e:
        out.error = str(e.message)[:300]
    finally:
        await adesso.finisci(redis, LAVORO)
    return out


async def count_today(session: AsyncSession, since: datetime) -> int:
    """The European items first seen since `since` (the card's «oggi»)."""
    return int(await session.scalar(select(func.count()).select_from(NewsRow).where(
        NewsRow.provider == PROVIDER, NewsRow.first_seen_at >= since)) or 0)
