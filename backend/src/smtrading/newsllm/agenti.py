"""The local model's reading of the news, for the agents' MCP news tools (owner decision of 09/12 22:30).

Each news item the model has read in the current version (PROMPT_VERSION + the configured model, as the lab sees
it) carries a compact `classificazione`: {tipo, grave, direzione, motivo, simbolo_verificato, classificata_at},
the empty ones left out but tipo, grave, simbolo_verificato and classificata_at. `grave` is the sentinel's
(`rules.final_grave`), not the model's raw flag. An item not read yet (or read with an error) has no
`classificazione`. Live reads: a classification is shown as soon as it exists (`classificata_at` says when).
The model's opinion, never an order signal: the agents verify the headline before acting on it."""

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.newsllm import rules
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version
from smtrading.storico.dati_models import NewsRow

FIELD = "classificazione"
_OPTIONAL = ("direzione", "motivo")


def classificazione(c: Any, title: str) -> dict[str, Any]:
    """The compact reading of `c` (a NewsClassification) for the headline `title`."""
    out: dict[str, Any] = {"tipo": c.tipo,
                           "grave": rules.final_grave(title or "", grave_modello=bool(c.grave_modello),
                                                      grave_regola=bool(c.grave_regola))}
    for k in _OPTIONAL:
        if getattr(c, k, None):
            out[k] = getattr(c, k)
    out["simbolo_verificato"] = c.simbolo
    at = c.classified_at
    out["classificata_at"] = at.isoformat() if isinstance(at, datetime) else at
    return out


def solo_gravi(items: Iterable[dict]) -> list[dict]:
    """The items whose classification is grave."""
    return [i for i in items if (i.get(FIELD) or {}).get("grave") is True]


def _current(version: str):
    return (NewsClassification.version == version, NewsClassification.esito == "ok")


async def by_news_ids(session: AsyncSession, ids: Iterable[int]) -> dict[int, dict]:
    """news_items id → its classificazione (current version, read ok)."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    version = await current_version(session)
    rows = (await session.execute(
        select(NewsClassification, NewsRow.title).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(NewsClassification.news_id.in_(ids), *_current(version)))).all()
    return {c.news_id: classificazione(c, t) for c, t in rows}


async def by_rows(session: AsyncSession, rows: Sequence[dict | None]) -> list[dict | None]:
    """For each row of `storico.dati.news_row` (None: no headline), the classificazione of the kept story with its
    link or its headline of the day (`link_key` / `title_key`, as `write_news` keeps it), or None."""
    lks = {r["link_key"] for r in rows if r}
    tks = {r["title_key"] for r in rows if r}
    if not lks:
        return [None] * len(rows)
    version = await current_version(session)
    found = (await session.execute(
        select(NewsClassification, NewsRow.title, NewsRow.link_key, NewsRow.title_key)
        .join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(or_(NewsRow.link_key.in_(lks), NewsRow.title_key.in_(tks)), *_current(version)))).all()
    by_link = {lk: classificazione(c, t) for c, t, lk, _ in found}
    by_title = {tk: classificazione(c, t) for c, t, _, tk in found}
    return [None if not r else by_link.get(r["link_key"]) or by_title.get(r["title_key"]) for r in rows]


async def gravi(session: AsyncSession, symbols: Sequence[str], since: datetime,
                limit: int) -> list[tuple[NewsRow, dict]]:
    """The kept stories published since `since` the model read as grave (final_grave) on one of `symbols` (its
    verified symbol, or a symbol the source tagged), newest first, at most `limit`."""
    syms = sorted({s.strip().upper() for s in symbols if s and s.strip()})
    if not syms:
        return []
    version = await current_version(session)
    rows = (await session.execute(
        select(NewsRow, NewsClassification).join(NewsClassification, NewsClassification.news_id == NewsRow.id)
        .where(*_current(version), NewsRow.published_at >= since,
               or_(NewsClassification.grave_regola.is_(True), NewsClassification.grave_modello.is_(True)),
               or_(NewsClassification.simbolo.in_(syms), NewsRow.symbols.overlap(syms)))
        .order_by(NewsRow.published_at.desc(), NewsRow.id.desc()))).all()
    out: list[tuple[NewsRow, dict]] = []
    for n, c in rows:
        card = classificazione(c, n.title)
        if card["grave"]:
            out.append((n, card))
            if len(out) >= limit:
                break
    return out


__all__ = ["FIELD", "by_news_ids", "by_rows", "classificazione", "gravi", "solo_gravi"]
