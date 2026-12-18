"""Italian sources (18/12/2026) end to end: real samples into `news_items`, the filter and its count, every followed
title linked (also beyond the model's list and by strategy), no translation of an Italian text, the wait after a
failure, and a broken source that never stops the others. Same fakes as `test_fontieu`."""

# ruff: noqa: F811  (the `env` fixture, imported then requested)

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from test_fontieu import env, news, rss, switch_on  # noqa: F401

from smtrading.fontieu import job as fjob
from smtrading.fontieu import raccolta, simboli, traduzione
from smtrading.fontieu import settings as fs
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm.classify import pending_news
from smtrading.watch.models import Watchlist, WatchlistItem

FIX = Path(__file__).parents[1] / "fixtures" / "fontieu"
NOW = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
BY = {f.codice: f for f in fs.fonti.FONTI_BASE}
TELE, ISTAT, BCE = BY["teleborsa"], BY["istat"], BY["bce_comunicati"]


async def watch(sm, *titles: tuple[str, str]) -> None:
    async with sm() as s:
        wl = (await s.scalars(select(Watchlist))).first()
        for sym, name in titles:
            s.add(Instrument(symbol=sym, name=name, asset_class=AssetClass.eu_equity, market="MTA", currency="EUR"))
        await s.flush()
        for sym, _ in titles:
            s.add(WatchlistItem(watchlist_id=wl.id, symbol=sym))
        await s.commit()


async def collect(env, *sources, now=NOW):
    async with env.http() as http:
        return await raccolta.raccogli(env.sm, env.redis, http, list(sources), now)


async def test_teleborsa_only_followed_titles_enter_once(env):
    await watch(env.sm, ("UCG.MI", "UniCredit S.p.A."), ("STMMI.MI", "STMicroelectronics N.V."))
    env.feeds[TELE.url] = (FIX / "rss_teleborsa.xml").read_bytes()
    out = await collect(env, TELE)
    assert out["teleborsa"] == {"voci": 5, "nuove": 2, "errore": None, "fuori_tema": 3}
    rows = await news(env.sm)
    assert [(r.title, r.symbols) for r in rows] == [
        ("UniCredit rimborsa anticipatamente i Tier 2 da 586,3 milioni in scadenza nel 2032", ["UCG.MI"]),
        ('Stm, Urso: "Risultato straordinario" il 93% di sì dei lavoratori all\'intesa', ["STMMI.MI"])]
    r = rows[1]
    assert (r.provider, r.source, r.language, r.country) == ("fonti_eu", TELE.nome, "it", "IT")
    assert r.published_at == datetime(2026, 12, 18, 12, 32, 43, tzinfo=UTC)
    assert r.link.startswith("https://www.teleborsa.it/DettaglioNews/95_2026-12-18_TLB/")
    assert await env.redis.keys("fontieu:sommario:*") == []  # an Italian text is not translated: nothing kept
    assert (await collect(env, TELE))["teleborsa"]["nuove"] == 0 and len(await news(env.sm)) == 2
    async with env.sm() as s:  # the same queue as every other news
        assert len(await pending_news(s, "v-test", now=datetime.now(UTC), limit=50)) == 2


async def test_istat_only_the_indicators(env):
    env.feeds[ISTAT.url] = (FIX / "rss_istat.xml").read_bytes()
    out = await collect(env, ISTAT)
    assert out["istat"] == {"voci": 4, "nuove": 2, "errore": None, "fuori_tema": 2}


async def test_old_items_of_a_filtered_source_stay_out_and_a_future_date_becomes_now(env):
    env.feeds[TELE.url] = rss(("Enel, utile in crescita", "https://x.example/1", NOW - timedelta(days=3), None),
                              ("Enel, nuovo piano", "https://x.example/2", NOW + timedelta(hours=5), None))
    assert (await collect(env, TELE))["teleborsa"]["nuove"] == 1
    (r,) = await news(env.sm)
    assert r.title == "Enel, nuovo piano" and r.published_at == NOW


async def test_every_followed_title_is_linked_also_beyond_the_models_list(env, monkeypatch):
    await watch(env.sm, *((f"AA{i:02d}.MI", f"Societa Numero{i:02d} S.p.A.") for i in range(simboli.MAX_CANDIDATES)),
                ("UCG.MI", "UniCredit S.p.A."))
    async with env.sm() as s:
        s.add(Instrument(symbol="TRN.MI", name="Terna S.p.A.", asset_class=AssetClass.eu_equity, market="MTA",
                         currency="EUR"))
        await s.commit()

    async def strategie(_session):
        return {"TRN.MI", "TSLA"}

    monkeypatch.setattr(simboli, "strategy_symbols", strategie)
    async with env.sm() as s:
        assert "UCG.MI" not in await simboli.interesse(s, NOW)
        got = await simboli.seguiti(s, NOW)
    assert {"UCG.MI", "TRN.MI", "ENEL.MI"} <= set(got) and "TSLA" not in got
    env.feeds[TELE.url] = rss(("UniCredit e Terna in rialzo", "https://x.example/1", NOW, None))
    await collect(env, TELE)
    assert (await news(env.sm))[0].symbols == ["TRN.MI", "UCG.MI"]


async def test_strategies_unreadable_leave_the_watched_titles(env, monkeypatch):
    async def rotto(_session):
        raise RuntimeError("boom")

    monkeypatch.setattr(simboli, "strategy_symbols", rotto)
    env.feeds[TELE.url] = rss(("Enel, nuovo piano", "https://x.example/1", NOW, None))
    assert (await collect(env, TELE))["teleborsa"]["nuove"] == 1


async def test_an_italian_news_costs_no_translation(env):
    await switch_on(env.sm, sources=("teleborsa", "bce_comunicati"))
    now = datetime.now(UTC).replace(microsecond=0)
    env.feeds[TELE.url] = rss(("Enel, nuovo piano", "https://x.example/1", now, "Testo"))
    await collect(env, TELE, BCE, now=now)
    async with env.sm() as s:
        assert {n.language for n in await traduzione.pending(s, env.redis, now, 50)} == {"en"}


@pytest.mark.parametrize("guasto", ["formato", "eccezione", "rete", "lenta"])
async def test_a_broken_source_never_stops_the_others(env, monkeypatch, guasto):
    env.feeds[TELE.url] = b"<html>manutenzione</html>" if guasto == "formato" else rss()
    vera = raccolta.feed.scarica

    async def scarica(http, url):
        if url == TELE.url:
            if guasto == "eccezione":
                raise RecursionError("boom")
            if guasto == "rete":
                raise httpx.ReadTimeout("lento")
            if guasto == "lenta":
                await asyncio.sleep(30)
        return await vera(http, url)

    monkeypatch.setattr(raccolta.feed, "scarica", scarica)
    monkeypatch.setattr(raccolta, "FONTE_S", 1.0)
    out = await collect(env, TELE, BCE)
    assert out["teleborsa"]["errore"] and out["teleborsa"]["nuove"] == 0
    assert out["bce_comunicati"] == {"voci": 2, "nuove": 2, "errore": None}


async def test_job_waits_longer_after_each_failure_and_tells_it(env):
    await switch_on(env.sm, sources=("teleborsa", "bce_comunicati"), model=None)
    env.feeds[TELE.url] = b"rotto"

    async def tick(minuti):
        n = len([u for u in env.feed_calls if u == TELE.url])
        await fjob.FontiEuJob(env.sm, env.redis, clock=lambda: NOW + timedelta(minutes=minuti)).tick()
        async with env.sm() as s:
            st = (await fs.load_state(s))["raccolta"]["fonti"]
        return len([u for u in env.feed_calls if u == TELE.url]) - n, st

    letta, st = await tick(0)
    assert letta == 1 and st["teleborsa"]["errore"] == "malformed XML — 1 errore di fila, riprovo dalle 22:30"
    assert (await tick(15))[0] == 0  # waits its 30 minutes; the ECB is read all the same
    assert len([u for u in env.feed_calls if u == BCE.url]) == 2
    letta, st = await tick(30)
    assert letta == 1 and "2 errori di fila, riprovo dalle 23:30" in st["teleborsa"]["errore"]
    letta, st = await tick(60)
    assert letta == 0 and "2 errori di fila" in st["teleborsa"]["errore"]  # still told while it waits
    env.feeds[TELE.url] = rss(("Enel, nuovo piano", "https://x.example/1", NOW, None))
    letta, st = await tick(90)
    assert letta == 1 and st["teleborsa"]["errore"] is None and st["teleborsa"]["nuove"] == 1
    assert (await tick(105))[0] == 0 and (await tick(120))[0] == 1  # back to its own interval
    async with env.sm() as s:  # switched off and on again: no wait is left
        await fs.save_switches(s, per_source={"teleborsa": False})
        await s.commit()
    env.feeds[TELE.url] = b"rotto"
    assert (await tick(135))[0] == 0
    async with env.sm() as s:
        await fs.save_switches(s, per_source={"teleborsa": True})
        await s.commit()
    letta, st = await tick(150)
    assert letta == 1 and "1 errore di fila" in st["teleborsa"]["errore"]
