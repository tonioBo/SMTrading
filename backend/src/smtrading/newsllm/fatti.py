"""The same fact told by several sources becomes one «fatto» (spec 2026-12-10-notizie-ripasso-arricchito, owner 10/12):
the agents and the sentinel see it once, with the number of sources (`n_fonti`) and the first one.

A news item read by the model joins a fact of the last/next WINDOW (by `published_at`) when, first deterministic:
- `titolo`: the same normalized headline (`storico.dati.normal_title`; the same headline of the same day is already
  one `news_items` row, this catches the other days);
- `simili`: the same verified principale symbol and a title similarity of at least SAME_AT;
then, only for the doubtful pairs (same symbol, similarity in [DOUBT_FROM, SAME_AT)), at most MAX_DOUBTS of them, the
model is asked (`confirm`: one small question, `same_fact_body`) → `modello`. A model that does not answer counts as
«not the same». Otherwise a new fact (`primo`). No embeddings (a later step). A news item keeps its fact once given.

Similarity: Jaccard of the normalized words of at least 3 letters (or numbers), without a few English/Italian stop
words."""

import hashlib
import json
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.newsllm.models import NewsFact, NewsFactMember
from smtrading.storico.dati import normal_title
from smtrading.storico.dati_models import NewsRow

WINDOW = timedelta(hours=48)
SAME_AT = 0.6
DOUBT_FROM = 0.3
MAX_DOUBTS = 3
CONFIRM_MAX_TOKENS = 20

_STOP = frozenset({"the", "and", "for", "with", "its", "from", "after", "into", "over", "amid", "this", "that",
                   "are", "has", "have", "was", "will", "says", "new", "del", "della", "per", "con", "dei", "delle",
                   "nel", "una", "gli", "alla", "sulle", "sul"})

Confirm = Callable[[str, str], Awaitable[bool | None]]


def words(title: str) -> set[str]:
    return {w for w in normal_title(title or "").split() if (len(w) >= 3 or w.isdigit()) and w not in _STOP}


def similarity(a: str, b: str) -> float:
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def chiave(title: str) -> str:
    t = normal_title(title or "") or (title or "").lower()
    return hashlib.sha256(f"f:{t}".encode()).hexdigest()


SAME_SYSTEM = ("Ti do due titoli di notizie finanziarie. Rispondi SOLO con JSON {\"stesso\": true|false}: true se "
               "raccontano lo stesso fatto (lo stesso evento, anche scritto in modo diverso o da fonti diverse), "
               "false se sono fatti diversi (anche sulla stessa società).")
SAME_SCHEMA: dict[str, Any] = {"type": "object", "properties": {"stesso": {"type": "boolean"}},
                               "required": ["stesso"], "additionalProperties": False}


def same_fact_body(model: str, a: str, b: str) -> dict[str, Any]:
    return {"model": model, "temperature": 0, "max_tokens": CONFIRM_MAX_TOKENS,
            "messages": [{"role": "system", "content": SAME_SYSTEM},
                         {"role": "user", "content": f"Titolo 1: {a}\nTitolo 2: {b}"}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "stesso", "schema": SAME_SCHEMA}}}


def parse_same(text: str) -> bool:
    raw = json.loads(text)
    if not isinstance(raw, dict) or not isinstance(raw.get("stesso"), bool):
        raise ValueError("not {stesso: bool}")  # noqa: TRY004 - a bad answer, like a bad value
    return raw["stesso"]


async def _join(session: AsyncSession, news: NewsRow, fact: NewsFact, key: str, simbolo: str | None,
                come: str) -> int:
    session.add(NewsFactMember(news_id=news.id, fatto_id=fact.id, chiave=key, simbolo=simbolo,
                               published_at=news.published_at, come=come))
    fact.n_fonti = (fact.n_fonti or 1) + 1
    if news.published_at < fact.prima_at:
        fact.prima_at, fact.primo_news_id = news.published_at, news.id
    fact.ultima_at = max(fact.ultima_at, news.published_at)
    await session.flush()
    return fact.id


async def assign(session: AsyncSession, news: NewsRow, simbolo: str | None, confirm: Confirm | None) -> int:
    """The fact of `news` (its verified principale `simbolo`, or None), given now if it has none. The caller commits."""
    member = await session.get(NewsFactMember, news.id)
    if member is not None:
        return member.fatto_id
    key = chiave(news.title)
    near = and_(NewsFactMember.published_at >= news.published_at - WINDOW,
                NewsFactMember.published_at <= news.published_at + WINDOW, NewsFactMember.news_id != news.id)
    match = NewsFactMember.chiave == key
    if simbolo:
        match = or_(match, NewsFactMember.simbolo == simbolo)
    rows = (await session.execute(select(NewsFactMember, NewsRow.title)
                                  .join(NewsRow, NewsRow.id == NewsFactMember.news_id)
                                  .where(near, match))).all()
    rows.sort(key=lambda r: abs((r[0].published_at - news.published_at).total_seconds()))
    found: tuple[int, str] | None = next(((m.fatto_id, "titolo") for m, _ in rows if m.chiave == key), None)
    if found is None and simbolo:
        scored = sorted(((similarity(news.title, t), m.fatto_id, t) for m, t in rows if m.simbolo == simbolo),
                        key=lambda x: -x[0])
        if scored and scored[0][0] >= SAME_AT:
            found = (scored[0][1], "simili")
        elif confirm is not None:
            asked: set[int] = set()
            for sim, fid, t in scored:
                if sim < DOUBT_FROM or len(asked) >= MAX_DOUBTS:
                    break
                if fid in asked:
                    continue
                asked.add(fid)
                if await confirm(news.title, t) is True:
                    found = (fid, "modello")
                    break
    if found is not None:
        fact = await session.get(NewsFact, found[0])
        if fact is not None:
            return await _join(session, news, fact, key, simbolo, found[1])
    fact = NewsFact(simbolo=simbolo, primo_news_id=news.id, prima_at=news.published_at,
                    ultima_at=news.published_at, n_fonti=1)
    session.add(fact)
    await session.flush()
    session.add(NewsFactMember(news_id=news.id, fatto_id=fact.id, chiave=key, simbolo=simbolo,
                               published_at=news.published_at, come="primo"))
    await session.flush()
    return fact.id


__all__ = ["DOUBT_FROM", "MAX_DOUBTS", "SAME_AT", "WINDOW", "Confirm", "assign", "chiave", "parse_same",
           "same_fact_body", "similarity"]
