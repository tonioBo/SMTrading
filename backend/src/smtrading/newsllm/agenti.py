"""The local model's reading of the news, for the agents' MCP news tools (owner decision of 09/12 22:30).

Each news item the model has read carries its current reading (`corrente`: the latest `ok` row, whatever the version:
a prompt or model change never hides the old reading before the night's ripasso reads it again) as a compact
`classificazione`: {tipo, grave, direzione, motivo, riassunto, titoli, simbolo_verificato, fatto_id, n_fonti,
classificata_at}, the empty ones left out but tipo, grave, simbolo_verificato and classificata_at. `riassunto` (Italian,
≤200 characters) and `titoli` (every verified title involved: simbolo, ruolo, direzione) since the prompt r3 (10/12);
`non_confermata` / `motivo_voce` (16/12, `informazioni.voci`): the local model read the item as an unconfirmed rumour
(absent: not read as one, or not looked at); `fatto_id` / `n_fonti`: the same fact told by several sources (`newsllm.fatti`), the tools show it once
(`uno_per_fatto`). `grave` is the sentinel's
(`rules.final_grave`), not the model's raw flag. An item not read yet (or read with an error) has no
`classificazione`. Live reads: a classification is shown as soon as it exists (`classificata_at` says when).
The model's opinion, never an order signal: the agents verify the headline before acting on it."""

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.informazioni.models import VoceNotizia
from smtrading.newsllm import rules
from smtrading.newsllm.models import NewsClassification, NewsFact, NewsFactMember
from smtrading.storico.dati_models import NewsRow

FIELD = "classificazione"
_OPTIONAL = ("direzione", "motivo", "riassunto", "titoli")


def classificazione(c: Any, title: str, fatto: tuple[int, int] | None = None,
                    voce: tuple[bool | None, str | None] | None = None) -> dict[str, Any]:
    """The compact reading of `c` (a NewsClassification) for the headline `title`; `fatto`: (fatto_id, n_fonti);
    `voce`: the rumour check's (non_confermata, motivo) (`informazioni.voci`), shown only when unconfirmed."""
    out: dict[str, Any] = {"tipo": c.tipo,
                           "grave": rules.final_grave(title or "", grave_modello=bool(c.grave_modello),
                                                      grave_regola=bool(c.grave_regola))}
    for k in _OPTIONAL:
        if getattr(c, k, None):
            out[k] = getattr(c, k)
    out["simbolo_verificato"] = c.simbolo
    if fatto is not None and fatto[0] is not None:
        out["fatto_id"], out["n_fonti"] = fatto[0], int(fatto[1] or 1)
    if voce is not None and voce[0] is True:
        out["non_confermata"] = True
        out["motivo_voce"] = voce[1]
    at = c.classified_at
    out["classificata_at"] = at.isoformat() if isinstance(at, datetime) else at
    return out


def solo_gravi(items: Iterable[dict]) -> list[dict]:
    """The items whose classification is grave."""
    return [i for i in items if (i.get(FIELD) or {}).get("grave") is True]


def uno_per_fatto(items: Iterable[dict]) -> list[dict]:
    """The items in order, each fact once (its first item: the newest when the list is newest first)."""
    seen: set[int] = set()
    out = []
    for i in items:
        f = (i.get(FIELD) or {}).get("fatto_id")
        if f is not None:
            if f in seen:
                continue
            seen.add(f)
        out.append(i)
    return out


def current():
    """The filter of the current readings: the latest `ok` row of each news item."""
    return (NewsClassification.corrente.is_(True), NewsClassification.esito == "ok")


def _with_fact(q):
    """+ (fatto_id, n_fonti, non_confermata, motivo_voce)."""
    return (q.add_columns(NewsFact.id, NewsFact.n_fonti, VoceNotizia.non_confermata, VoceNotizia.motivo)
            .outerjoin(NewsFactMember, NewsFactMember.news_id == NewsClassification.news_id)
            .outerjoin(NewsFact, NewsFact.id == NewsFactMember.fatto_id)
            .outerjoin(VoceNotizia, (VoceNotizia.news_id == NewsClassification.news_id) & (VoceNotizia.esito == "ok")))


async def by_news_ids(session: AsyncSession, ids: Iterable[int]) -> dict[int, dict]:
    """news_items id → its classificazione (the current reading)."""
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    rows = (await session.execute(_with_fact(
        select(NewsClassification, NewsRow.title).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(NewsClassification.news_id.in_(ids), *current())))).all()
    return {c.news_id: classificazione(c, t, (fid, nf), (nc, mv)) for c, t, fid, nf, nc, mv in rows}


async def by_rows(session: AsyncSession, rows: Sequence[dict | None]) -> list[dict | None]:
    """For each row of `storico.dati.news_row` (None: no headline), the classificazione of the kept story with its
    link or its headline of the day (`link_key` / `title_key`, as `write_news` keeps it), or None."""
    lks = {r["link_key"] for r in rows if r}
    tks = {r["title_key"] for r in rows if r}
    if not lks:
        return [None] * len(rows)
    found = (await session.execute(_with_fact(
        select(NewsClassification, NewsRow.title, NewsRow.link_key, NewsRow.title_key)
        .join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(or_(NewsRow.link_key.in_(lks), NewsRow.title_key.in_(tks)), *current())))).all()
    by_link = {lk: classificazione(c, t, (fid, nf), (nc, mv)) for c, t, lk, _, fid, nf, nc, mv in found}
    by_title = {tk: classificazione(c, t, (fid, nf), (nc, mv)) for c, t, _, tk, fid, nf, nc, mv in found}
    return [None if not r else by_link.get(r["link_key"]) or by_title.get(r["title_key"]) for r in rows]


async def gravi(session: AsyncSession, symbols: Sequence[str], since: datetime,
                limit: int) -> list[tuple[NewsRow, dict]]:
    """The kept stories published since `since` the model read as grave (final_grave) on one of `symbols` (its
    verified symbol, a title involved, or a symbol the source tagged), newest first, each fact once, at most
    `limit`."""
    syms = sorted({s.strip().upper() for s in symbols if s and s.strip()})
    if not syms:
        return []
    rows = (await session.execute(_with_fact(
        select(NewsRow, NewsClassification).join(NewsClassification, NewsClassification.news_id == NewsRow.id)
        .where(*current(), NewsRow.published_at >= since,
               or_(NewsClassification.grave_regola.is_(True), NewsClassification.grave_modello.is_(True)),
               or_(NewsClassification.simbolo.in_(syms), NewsClassification.simboli.overlap(syms),
                   NewsRow.symbols.overlap(syms)))
        .order_by(NewsRow.published_at.desc(), NewsRow.id.desc())))).all()
    out: list[tuple[NewsRow, dict]] = []
    facts: set[int] = set()
    for n, c, fid, nf, nc, mv in rows:
        card = classificazione(c, n.title, (fid, nf), (nc, mv))
        if not card["grave"] or (fid is not None and fid in facts):
            continue
        if fid is not None:
            facts.add(fid)
        if card["grave"]:
            out.append((n, card))
            if len(out) >= limit:
                break
    return out


__all__ = ["FIELD", "by_news_ids", "by_rows", "classificazione", "current", "gravi", "solo_gravi", "uno_per_fatto"]
