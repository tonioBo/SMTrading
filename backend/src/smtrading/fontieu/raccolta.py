"""One collection of the European sources switched on: each feed read once, its items written into `news_items`
(`storico.dati.write_news`: one story per link and per headline of the day; the symbols a known story lacked are
added), provider PROVIDER, the source's name, language and country. A feed is read only when its site's robots.txt
lets our feed User-Agent read it (`common.robots`, as uso 6; no robots.txt: allowed, unreadable: not): otherwise its
outcome says why (ROBOTS_NO, ROBOTS_ILLEGGIBILE) and nothing is asked. A source whose item title is only the issuer's
name (CNMV) gets the headline «issuer: subject» (`feed.titolo_emittente`): the subject tells the story, and two
filings of an issuer on the same day stay two stories. Symbols: the titles of interest cited in the
headline or the summary (`simboli.collega`), and a company feed's own symbol. The summary never goes to Postgres
(the archive keeps no article text): it waits in Redis SUMMARY_TTL_S for the translation, then goes.

A source with a filter (`Fonte.filtro`, the Italian ones) keeps only the items `filtro.tiene` lets in and not older than
MAX_ETA (each item kept costs a reading of the local model), and says how many it left out (`fuori_tema`). A date in the
future becomes the time of the reading. An Italian text is not translated: its summary is not kept.

A source that fails, in any way, or whose reading (robots.txt, redirects, the feed: not the linking of its items, done
in a thread afterwards) takes more than FONTE_S is told in its outcome and does not stop the others; nothing
raises out of `raccogli`."""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common import robots
from smtrading.flow import pulses
from smtrading.fontieu import feed, filtro, simboli
from smtrading.fontieu.cita import PROVIDER
from smtrading.fontieu.fonti import Fonte
from smtrading.storico.dati import news_row, write_news
from smtrading.storico.dati_models import NewsRow

log = logging.getLogger(__name__)

NON_TRADOTTA = "it"  # already in the language of the translation
SUMMARY_KEY = "fontieu:sommario:"
SUMMARY_TTL_S = 3 * 24 * 3600
MAX_ITEMS = 100  # per feed and collection, newest first
MAX_ETA = timedelta(days=2)  # for the sources with a filter
FONTE_S = 60.0  # the network reading of one source, robots.txt and redirects included
ROBOTS_NO = "robots.txt non permette la lettura"
ROBOTS_ILLEGGIBILE = "robots.txt non leggibile: feed non letto"


def _rows(fonte: Fonte, voci: list[feed.Voce], interesse: dict[str, str], now: datetime) -> tuple[list[dict[str, Any]], int]:
    """(the rows to write, the items the source's filter left out)."""
    out, fuori = [], 0
    for v in sorted(voci, key=lambda v: v.pubblicata, reverse=True)[:MAX_ITEMS]:
        titolo = feed.titolo_emittente(v) if fonte.emittente_nel_titolo else v.titolo
        syms = set(simboli.collega(f"{titolo}\n{v.sommario or ''}", interesse, fonte.lingua))
        if fonte.simbolo:
            syms.add(fonte.simbolo)
        if fonte.filtro and (v.pubblicata < now - MAX_ETA or not filtro.tiene(fonte.filtro, titolo, syms)):
            fuori += 1
            continue
        r = news_row(PROVIDER, titolo, v.link, fonte.nome, min(v.pubblicata, now), syms, language=fonte.lingua,
                     country=fonte.paese, now=now)
        if r is not None:
            r["_sommario"] = v.sommario if fonte.lingua != NON_TRADOTTA else None
            out.append(r)
    return out, fuori


async def _keep_summaries(session: AsyncSession, redis: Any, rows: list[dict[str, Any]]) -> None:
    with_summary = {r["link_key"]: r["_sommario"] for r in rows if r.get("_sommario")}
    if not with_summary or redis is None:
        return
    ids = (await session.execute(select(NewsRow.id, NewsRow.link_key)
                                 .where(NewsRow.link_key.in_(list(with_summary))))).all()
    try:
        for nid, lk in ids:
            await redis.set(f"{SUMMARY_KEY}{nid}", with_summary[lk], ex=SUMMARY_TTL_S, nx=True)
    except Exception:
        log.info("fonti europee: summaries not kept in Redis", exc_info=True)


async def _robots(http: httpx.AsyncClient, url: str, cache: dict, errori: dict[str, str]) -> None:
    """FeedError when robots.txt keeps us from reading the feed (`common.robots`, our feed User-Agent)."""
    rp = await robots.regole(http, url, cache, user_agent=feed.USER_AGENT, timeout=feed.TIMEOUT_S, errori=errori)
    if rp is None:
        raise feed.FeedError(ROBOTS_ILLEGGIBILE, next((g for s, g in errori.items() if url.startswith(f"{s}/")), None))
    if not rp.can_fetch(feed.USER_AGENT, url):
        raise feed.FeedError(ROBOTS_NO)


def _errore(testo: str, guasto: str | None = None) -> dict[str, Any]:
    return {"voci": 0, "nuove": 0, "errore": testo[:200], **({"guasto": guasto} if guasto else {})}


async def _seguiti(sm: async_sessionmaker[AsyncSession], now: datetime) -> dict[str, str]:
    """`simboli.seguiti`; without the strategies' symbols when they cannot be read."""
    try:
        async with sm() as s:
            return await simboli.seguiti(s, now)
    except Exception:
        log.warning("fonti europee: the strategies' symbols not read", exc_info=True)
        async with sm() as s:
            return await simboli.interesse(s, now, limite=None)


async def raccogli(sm: async_sessionmaker[AsyncSession], redis: Any, http: httpx.AsyncClient, fonti: list[Fonte],
                   now: datetime) -> dict[str, dict[str, Any]]:
    """{codice: {voci, nuove, errore, fuori_tema (sources with a filter), guasto (an error not of the feed itself:
    «connessione», «server», «nostro», see `attese`)}} for each source read."""
    out: dict[str, dict[str, Any]] = {}
    if not fonti:
        return out
    interesse = await _seguiti(sm, now)
    regole: dict = {}  # robots.txt per site, for this collection
    errori: dict[str, str] = {}  # and why one could not be read
    for f in fonti:
        try:
            async with asyncio.timeout(FONTE_S):
                await _robots(http, f.url, regole, errori)
                voci = feed.parse_feed(await feed.scarica(http, f.url), f.fuso)
            # in a thread: a hundred items over a hundred titles take seconds, the worker's other jobs go on
            rows, fuori = await asyncio.to_thread(_rows, f, voci, interesse, now)
        except feed.FeedError as e:
            out[f.codice] = _errore(str(e), e.guasto)
            continue
        except TimeoutError:
            out[f.codice] = _errore("lettura troppo lenta, interrotta", "connessione")
            continue
        except Exception as e:  # whatever a feed contains, the other sources go on
            log.warning("fonti europee: %s not read", f.codice, exc_info=True)
            out[f.codice] = _errore(f"lettura non riuscita ({type(e).__name__})")
            continue
        try:
            async with sm() as s:
                nuove = await write_news(s, rows)
                await _keep_summaries(s, redis, rows)
                await s.commit()
        except Exception:  # a bad batch never stops the other sources
            log.warning("fonti europee: %s not written", f.codice, exc_info=True)
            out[f.codice] = {"voci": len(voci), "nuove": 0, "guasto": "nostro",
                             "errore": "scrittura non riuscita nel nostro archivio, riprovo alla prossima raccolta"}
            await pulses.add(redis, pulses.STORICO_D, "ds", "notizie", ok=False)
            continue
        out[f.codice] = {"voci": len(voci), "nuove": nuove, "errore": None,
                         **({"fuori_tema": fuori} if f.filtro else {})}
        await pulses.add(redis, pulses.STORICO_D, "ds", "notizie", n=nuove)  # Fonti dati → Storico on the river
    return out
