"""The record of the withheld texts (`testi_sospetti`) and the questions asked to it. A finding only ever adds: the
reasons of the patterns and of the local model are joined, none clears the other; only the owner releases a text
(`libera`), and a different suspicious text under the same headline closes it again. Callers commit.

What withholds: the patterns, on the text itself, always; and for BLOCCO after the patterns found a news item of
`news_items` (often its body text, which most tools do not show), its headline, from the sources that had it and from
any source with less than NOTA_DA stories here: a blog copying a Reuters headline cannot hide Reuters. The local
model's flag alone (review 19/12) is recorded and told, never withheld."""

import hashlib
import logging
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.newsllm import settings as gpu
from smtrading.protezione import schemi
from smtrading.protezione.guardia import AVVISO, Noto, Trovato, coperto, fonte, impronta
from smtrading.protezione.models import TestoSospetto
from smtrading.storico.dati_models import NewsRow

log = logging.getLogger(__name__)

SWITCH = "protezione_testi"
BLOCCO = timedelta(days=7)
NOTA_DA = 20
TITOLO_MAX = 1000
ESTRATTO_MAX = 6000  # a longer text cannot be released whole: the rest stays withheld
# the reasons joined; `da` both when patterns and model found it; every suspicious text kept, the newest first; the
# news item once known. A row reaching here from the patterns is suspicious beyond what was released: closed again
_NUOVO = "excluded.da = 'schema' AND t.liberato_at IS NOT NULL"
_UPSERT = text(f"""
INSERT INTO testi_sospetti AS t (impronta, news_id, da, motivi, titolo, estratto, fonte, link, simboli, pubblicata_at,
                                 trovato_at, strumento, volte, trattenuto_at, fonti, bloccata_fino)
VALUES (:impronta, :news_id, :da, CAST(:motivi AS varchar[]), :titolo, :estratto, :fonte, :link,
        CAST(:simboli AS varchar[]), :pubblicata, :at, :strumento, :volte, :trattenuto, CAST(:fonti AS varchar[]),
        :blocco)
ON CONFLICT (impronta) DO UPDATE SET
    news_id = coalesce(t.news_id, excluded.news_id),
    da = CASE WHEN cardinality(excluded.motivi) = 0 OR t.da = excluded.da THEN t.da ELSE 'entrambi' END,
    motivi = ARRAY(SELECT DISTINCT m FROM unnest(t.motivi || excluded.motivi) m ORDER BY m),
    estratto = CASE WHEN excluded.estratto IS NULL
                      OR position(excluded.estratto IN concat_ws(E'\\n', t.titolo, t.estratto)) > 0 THEN t.estratto
                    ELSE left(concat_ws(E'\\n', excluded.estratto, t.estratto), {ESTRATTO_MAX}) END,
    strumento = coalesce(excluded.strumento, t.strumento),
    volte = t.volte + excluded.volte,
    trattenuto_at = coalesce(excluded.trattenuto_at, t.trattenuto_at),
    fonti = ARRAY(SELECT DISTINCT f FROM unnest(t.fonti || excluded.fonti) f ORDER BY f),
    bloccata_fino = greatest(t.bloccata_fino, excluded.bloccata_fino),
    avvisato_at = CASE WHEN {_NUOVO} THEN NULL ELSE t.avvisato_at END,
    trovato_at = CASE WHEN {_NUOVO} THEN excluded.trovato_at ELSE t.trovato_at END,
    liberato_da = CASE WHEN {_NUOVO} THEN NULL ELSE t.liberato_da END,
    liberato_at = CASE WHEN {_NUOVO} THEN NULL ELSE t.liberato_at END
""")


async def acceso(session: AsyncSession) -> bool:
    return (await gpu.load_switches(session))[SWITCH]


def _cut(v: str | None, n: int) -> str | None:
    v = (v or "").replace("\x00", "")
    return v[:n] or None


def _ora(v: str | None) -> datetime | None:
    try:
        t = datetime.fromisoformat(v) if v else None
    except ValueError:
        return None
    return t if t is None or t.tzinfo else t.replace(tzinfo=UTC)


async def segna(session: AsyncSession, news: Any, motivi: Iterable[str], *, da: str, estratto: str | None,
                now: datetime | None = None) -> None:
    """A news item of `news_items` found suspicious by the patterns (`da` schema: its headline blocked for BLOCCO) or
    by the model (modello: only recorded). Of the patterns, only what was not released (`coperto`)."""
    now = now or datetime.now(UTC)
    schema = da == "schema"
    await session.execute(_UPSERT, {
        "impronta": impronta(news.title), "news_id": news.id, "da": da, "motivi": sorted(set(motivi)),
        "titolo": _cut(news.title, TITOLO_MAX), "estratto": _cut(estratto, ESTRATTO_MAX),
        "fonte": _cut(news.source or news.provider, 200), "link": _cut(news.link, 2000),
        "simboli": list(news.symbols or []), "pubblicata": news.published_at, "at": now,
        "strumento": None, "volte": 0, "trattenuto": None,
        "fonti": [fonte(news.source or news.provider)[:200]] if schema else [], "blocco": now + BLOCCO if schema else None})


async def trattenuti(session: AsyncSession, strumento: str, trovati: Sequence[Trovato]) -> None:
    """The items withheld from an agent's answer, each counted once per answer (in order: no deadlock)."""
    now = datetime.now(UTC)
    for t in sorted({t.impronta: t for t in trovati}.values(), key=lambda t: t.impronta):
        await session.execute(_UPSERT, {
            "impronta": t.impronta, "news_id": None, "da": "schema", "motivi": list(t.motivi),
            "titolo": _cut(t.titolo, TITOLO_MAX), "estratto": _cut(t.estratto, ESTRATTO_MAX),
            "fonte": _cut(t.fonte, 200), "link": _cut(t.link, 2000), "simboli": t.simboli,
            "pubblicata": _ora(t.pubblicata), "at": now, "strumento": strumento, "volte": 1, "trattenuto": now,
            "fonti": [], "blocco": None})


def _testo(r: Any) -> str:
    return "\n".join(x for x in (r.titolo, r.estratto) if x)


async def leggi(session: AsyncSession, chiavi: Collection[str], fonti: Iterable[str | None] = (), *,
                now: datetime | None = None) -> Noto:
    """What is blocked and what is released among the fingerprints `chiavi`; `fonti`: the sources in the answer."""
    if not chiavi:
        return Noto()
    now = now or datetime.now(UTC)
    righe = (await session.execute(select(
        TestoSospetto.impronta, TestoSospetto.fonti, TestoSospetto.bloccata_fino, TestoSospetto.liberato_at,
        TestoSospetto.titolo, TestoSospetto.estratto).where(TestoSospetto.impronta.in_(list(chiavi))))).all()
    bloccati = {r.impronta: frozenset(r.fonti or ()) for r in righe
                if r.liberato_at is None and r.bloccata_fino is not None and r.bloccata_fino > now}
    nomi = {f for f in map(fonte, fonti) if f} if bloccati else set()
    note: set[str] = set()
    if nomi:
        chi = func.lower(func.coalesce(NewsRow.source, NewsRow.provider))
        note = set(await session.scalars(select(chi).where(chi.in_(nomi)).group_by(chi)
                                         .having(func.count() >= NOTA_DA)))
    return Noto(bloccati, {r.impronta: _testo(r) for r in righe if r.liberato_at is not None}, frozenset(note))


@dataclass(frozen=True)
class Esito:
    """`trattenuta`: the agents do not read it; `motivi` also of a news only flagged by the model."""
    trattenuta: bool
    motivi: tuple[str, ...]


async def esamina(session: AsyncSession, voci: Sequence[tuple[str, str | None, Sequence[str | None]]], *,
                  now: datetime | None = None) -> list[Esito]:
    """(headline, source, its other texts) of each news → what becomes of it, by the rules of the agents' gate."""
    noto = await leggi(session, {impronta(t) for t, _, _ in voci}, [f for _, f, _ in voci], now=now)
    return [_esito(noto, *v) for v in voci]


def _esito(noto: Noto, titolo: str, da: str | None, testi: Sequence[str | None]) -> Esito:
    k = impronta(titolo)
    motivi = {m for x in (titolo, *testi) if x and not coperto(x, noto.liberati.get(k)) for m in schemi.controlla(x)}
    return Esito(bool(motivi) or noto.blocca(k, da), tuple(sorted(motivi)))


async def trattenuta(session: AsyncSession, news: Any, *testi: str | None) -> bool:
    """True when the agents may not read this news item (headline, or its other `testi`), for a text of ours that
    quotes it. Never raises: without the registro, the patterns alone."""
    try:
        async with session.begin_nested():
            if not await acceso(session):
                return False
            (e,) = await esamina(session, [(news.title, news.source or news.provider, testi)])
            return e.trattenuta
    except Exception:
        log.warning("protezione: registro not readable, patterns only", exc_info=True)
        return bool(schemi.controlla(news.title, *testi))


async def titolo_per_agenti(session: AsyncSession, news: Any) -> str:
    return AVVISO if await trattenuta(session, news) else news.title


async def oscura(session: AsyncSession, righe: list[tuple[Any, dict | None]]) -> list[tuple[Any, dict | None]]:
    """(news row, its classificazione) pairs for a local model that writes for the agents: a withheld news keeps
    its place with AVVISO as headline and without link and readings (a copy: the database row is not touched)."""
    if not righe or not await acceso(session):
        return righe
    esiti = await esamina(session, [(n.title, n.source or n.provider, ((c or {}).get("riassunto"), (c or {}).get("motivo")))
                                    for n, c in righe])
    out: list[tuple[Any, dict | None]] = []
    for (n, c), e in zip(righe, esiti, strict=True):
        if e.trattenuta:
            n = SimpleNamespace(**{k: getattr(n, k) for k in ("id", "published_at", "source", "provider", "symbols")},
                                title=AVVISO, link=None)
            c = {k: v for k, v in c.items() if k not in ("riassunto", "motivo", "motivo_voce")} if c else c
        out.append((n, c))
    return out


def versione(r: Any) -> str:
    """The text the owner is looking at: a release is for that text only."""
    return hashlib.sha256(_testo(r).encode()).hexdigest()[:16]


async def libera(session: AsyncSession, r: TestoSospetto, *, da: str, now: datetime | None = None) -> None:
    """Released by the owner («non è un inganno»): the agents read this text again."""
    r.liberato_at, r.liberato_da = now or datetime.now(UTC), da[:200]
    await session.flush()


async def recenti(session: AsyncSession, now: datetime, *, giorni: int = 30, limit: int = 50) -> list[TestoSospetto]:
    return list(await session.scalars(select(TestoSospetto).where(
        TestoSospetto.trovato_at >= now - timedelta(days=giorni))
        .order_by(TestoSospetto.trovato_at.desc(), TestoSospetto.id.desc()).limit(limit)))
