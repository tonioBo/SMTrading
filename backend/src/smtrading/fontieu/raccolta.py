"""One collection of the European sources switched on: each feed read once, its items written into `news_items`
(`storico.dati.write_news`: one story per link and per headline of the day; the symbols a known story lacked are
added), provider PROVIDER, the source's name, language and country. A feed is read only when its site's robots.txt
lets our feed User-Agent read it (`common.robots`, as uso 6; no robots.txt: allowed, unreadable: not): otherwise its
outcome says why (ROBOTS_NO, ROBOTS_ILLEGGIBILE) and nothing is asked. A source whose item title is only the issuer's
name (CNMV) gets the headline «issuer: subject» (`feed.titolo_emittente`): the subject tells the story, and two
filings of an issuer on the same day stay two stories. Symbols: the titles of interest cited in the
headline or the summary (`simboli.collega`), and a company feed's own symbol. The summary never goes to Postgres
(the archive keeps no article text): it waits in Redis SUMMARY_TTL_S for the translation, then goes.

A source that fails is told in its outcome and does not stop the others; nothing raises out of `raccogli`."""

import logging
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common import robots
from smtrading.flow import pulses
from smtrading.fontieu import feed, simboli
from smtrading.fontieu.fonti import Fonte
from smtrading.storico.dati import news_row, write_news
from smtrading.storico.dati_models import NewsRow

log = logging.getLogger(__name__)

PROVIDER = "fonti_eu"
SUMMARY_KEY = "fontieu:sommario:"
SUMMARY_TTL_S = 3 * 24 * 3600
MAX_ITEMS = 100  # per feed and collection, newest first
ROBOTS_NO = "robots.txt non permette la lettura"
ROBOTS_ILLEGGIBILE = "robots.txt non leggibile: feed non letto"


def _rows(fonte: Fonte, voci: list[feed.Voce], interesse: dict[str, str], now: datetime) -> list[dict[str, Any]]:
    out = []
    for v in sorted(voci, key=lambda v: v.pubblicata, reverse=True)[:MAX_ITEMS]:
        titolo = feed.titolo_emittente(v) if fonte.emittente_nel_titolo else v.titolo
        syms = set(simboli.collega(f"{titolo}\n{v.sommario or ''}", interesse))
        if fonte.simbolo:
            syms.add(fonte.simbolo)
        r = news_row(PROVIDER, titolo, v.link, fonte.nome, v.pubblicata, syms, language=fonte.lingua,
                     country=fonte.paese, now=now)
        if r is not None:
            r["_sommario"] = v.sommario
            out.append(r)
    return out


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


async def _robots_no(http: httpx.AsyncClient, url: str, cache: dict) -> str | None:
    """Why robots.txt keeps us from reading the feed (`common.robots`, our feed User-Agent), or None: allowed."""
    rp = await robots.regole(http, url, cache, user_agent=feed.USER_AGENT, timeout=feed.TIMEOUT_S)
    if rp is None:
        return ROBOTS_ILLEGGIBILE
    return None if rp.can_fetch(feed.USER_AGENT, url) else ROBOTS_NO


async def raccogli(sm: async_sessionmaker[AsyncSession], redis: Any, http: httpx.AsyncClient, fonti: list[Fonte],
                   now: datetime) -> dict[str, dict[str, Any]]:
    """{codice: {voci, nuove, errore}} for each source read."""
    out: dict[str, dict[str, Any]] = {}
    if not fonti:
        return out
    async with sm() as s:
        interesse = await simboli.interesse(s, now)
    regole: dict = {}  # robots.txt per site, for this collection
    for f in fonti:
        if (motivo := await _robots_no(http, f.url, regole)) is not None:
            out[f.codice] = {"voci": 0, "nuove": 0, "errore": motivo}
            continue
        try:
            voci = feed.parse_feed(await feed.scarica(http, f.url))
        except feed.FeedError as e:
            out[f.codice] = {"voci": 0, "nuove": 0, "errore": str(e)[:200]}
            continue
        rows = _rows(f, voci, interesse, now)
        try:
            async with sm() as s:
                nuove = await write_news(s, rows)
                await _keep_summaries(s, redis, rows)
                await s.commit()
        except Exception:  # a bad batch never stops the other sources
            log.warning("fonti europee: %s not written", f.codice, exc_info=True)
            out[f.codice] = {"voci": len(voci), "nuove": 0, "errore": "scrittura non riuscita"}
            await pulses.add(redis, pulses.STORICO_D, "ds", "notizie", ok=False)
            continue
        out[f.codice] = {"voci": len(voci), "nuove": nuove, "errore": None}
        await pulses.add(redis, pulses.STORICO_D, "ds", "notizie", n=nuove)  # Fonti dati → Storico on the river
    return out
