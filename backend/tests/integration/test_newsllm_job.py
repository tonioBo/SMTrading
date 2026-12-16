"""The worker job «notizie modello locale»: nothing while the master switch is off, a round every 15 minutes, the
backfill only at night and when its switch is on, the alerts only when the sentinel switch is on, and the state the
portal and the system sentinel read."""

# ruff: noqa: F811  (the `env` fixture of test_newsllm_classify, imported then requested)

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select
from test_newsllm_classify import env  # noqa: F401

from smtrading.connectors.models import Connector
from smtrading.newsllm import settings
from smtrading.newsllm.job import NewsLlmJob
from smtrading.newsllm.models import NewsClassification
from smtrading.storico.dati_models import NewsRow

DAY = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)  # 16:00 in Rome
NIGHT = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)  # 02:00 in Rome


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


async def switches(env, **on):
    async with env.sm() as s:
        await settings.save_switches(s, on)
        await s.commit()


async def count(env) -> int:
    async with env.sm() as s:
        return int(await s.scalar(select(func.count()).select_from(NewsClassification)))


async def state(env) -> dict:
    async with env.sm() as s:
        return await settings.load_state(s)


def job(env, clock) -> NewsLlmJob:
    return NewsLlmJob(env.sm, env.redis, clock=clock)


async def test_master_off_no_call(env):
    await env.news("Tesla news", DAY - timedelta(hours=1))
    await switches(env, modello=False, classificazione=True, recupero=True)
    assert await job(env, Clock(DAY)).tick() is None
    assert env.calls == [] and await count(env) == 0


async def test_round_every_15_minutes(env):
    await switches(env, classificazione=True)
    clock = Clock(DAY)
    j = job(env, clock)
    await env.news("Tesla news 1", DAY - timedelta(hours=1))
    await j.tick()
    assert await count(env) == 1
    st = await state(env)
    assert st["ultimo_giro"]["classificate"] == 1 and st["ultima_risposta"] and st["unreachable_since"] is None
    assert st["modello"]["raggiungibile"] is True and st["modello"]["caricato"] is False
    await env.news("Tesla news 2", DAY)
    clock.t = DAY + timedelta(minutes=5)
    await j.tick()
    assert await count(env) == 1  # not due yet
    clock.t = DAY + timedelta(minutes=15)
    await j.tick()
    assert await count(env) == 2


async def test_unreachable_sets_since_once_and_clears_on_answer(env):
    await switches(env, classificazione=True)
    await env.news("Tesla news", DAY - timedelta(hours=1))
    clock = Clock(DAY)
    j = job(env, clock)
    env.probe["down"] = True
    await j.tick()
    st = await state(env)
    assert st["unreachable_since"] == DAY.isoformat() and st["modello"]["raggiungibile"] is False
    assert await count(env) == 0
    clock.t = DAY + timedelta(minutes=1)
    await j.tick()
    assert (await state(env))["unreachable_since"] == DAY.isoformat()  # set once
    async with env.sm() as s:
        assert (await s.get(Connector, "local_llm")).health_status == "error"
    env.probe["down"] = False
    clock.t = DAY + timedelta(minutes=2)
    await j.tick()  # the round was still due: it runs as soon as the model answers
    st = await state(env)
    assert st["unreachable_since"] is None and await count(env) == 1


async def test_backfill_only_in_window_and_when_on(env):
    await switches(env, recupero=True)
    for d in range(1, 4):
        await env.news(f"Old Tesla news {d}", NIGHT - timedelta(days=30 + d), seen=NIGHT - timedelta(days=30 + d))
    await job(env, Clock(DAY)).tick()
    assert await count(env) == 0  # daytime
    await job(env, Clock(NIGHT)).tick()
    assert await count(env) == 3
    rec = (await state(env))["recupero"]
    assert rec["notte"] == "2026-12-09" and rec["classificate"] == 3 and rec["finito"] is True
    await switches(env, recupero=False)
    await env.news("Another old one", NIGHT - timedelta(days=40), seen=NIGHT - timedelta(days=40))
    await job(env, Clock(NIGHT + timedelta(minutes=1))).tick()
    assert await count(env) == 3


async def test_alerts_only_when_sentinel_on(env, monkeypatch):
    from smtrading.newsllm import job as job_mod

    seen = []

    async def fake_alerts(session, redis, row_ids, *, now):
        seen.append(list(row_ids))
        return {"avvisi": 0, "riepilogo": 0}

    monkeypatch.setattr(job_mod, "sentinel_alerts", fake_alerts)
    await switches(env, classificazione=True)
    await env.news("Tesla news", DAY - timedelta(hours=1))
    clock = Clock(DAY)
    j = job(env, clock)
    await j.tick()
    assert seen == []
    await switches(env, sentinella=True)
    await env.news("Tesla news 2", DAY)
    clock.t = DAY + timedelta(minutes=15)
    await j.tick()
    assert len(seen) == 1 and len(seen[0]) == 1


async def test_a_failing_tick_never_raises(env, monkeypatch):
    from smtrading.newsllm import job as job_mod

    async def boom(*a, **kw):
        raise httpx.ReadTimeout("x")

    monkeypatch.setattr(job_mod, "classify_batch", boom)
    await switches(env, classificazione=True)
    assert await job(env, Clock(DAY)).safe_tick() is None


async def test_a_failed_round_does_not_stay_failed_when_nothing_new(env):
    """A round that fails after a good probe (llama-swap killed mid-round), then rounds with nothing new: a reachable
    probe and a clean round end the failure (no false «sentinella cieca»), and the night's backfill is not held."""
    await switches(env, classificazione=True, recupero=True)
    await env.news("Tesla news", DAY - timedelta(hours=1))
    env.replies.append(httpx.ConnectError("refused"))
    clock = Clock(DAY)
    j = job(env, clock)
    await j.tick()
    st = await state(env)
    assert st["round_failed"] is True and st["unreachable_since"] == DAY.isoformat()
    async with env.sm() as s:  # the news is gone from the queue (e.g. classified by an older round)
        await s.execute(sa_delete(NewsRow))
        await s.commit()
    clock.t = DAY + timedelta(minutes=16)
    await j.tick()  # model reachable, an empty round
    st = await state(env)
    assert st["round_failed"] is False and st["unreachable_since"] is None
    await env.news("Old Tesla news", NIGHT - timedelta(days=30), seen=NIGHT - timedelta(days=30))
    clock.t = NIGHT
    await j.tick()
    assert await count(env) == 1  # the backfill ran


async def test_a_failed_backfill_batch_does_not_stop_the_backfill(env):
    """Recupero on, classificazione off: one failed batch, the next minutes go on."""
    await switches(env, recupero=True)
    for d in (1, 2):
        await env.news(f"Old news {d}", NIGHT - timedelta(days=30 + d), seen=NIGHT - timedelta(days=30 + d))
    env.replies.append(httpx.ConnectError("refused"))
    clock = Clock(NIGHT)
    j = job(env, clock)
    await j.tick()
    assert await count(env) == 0
    clock.t = NIGHT + timedelta(minutes=1)
    await j.tick()
    assert await count(env) == 2
    assert (await state(env))["unreachable_since"] is None


async def _read_by_old_version(env, title, days=30):
    nid = await env.news(title, NIGHT - timedelta(days=days), seen=NIGHT - timedelta(days=days))
    async with env.sm() as s:
        s.add(NewsClassification(news_id=nid, version="r2-libero-2|qwen3-4b-instruct-2507",
                                 model="qwen3-4b-instruct-2507", esito="ok", tipo="altro", corrente=True))
        await s.commit()
    return nid


async def test_ripasso_off_by_default_then_after_the_arrears(env, monkeypatch):
    """The ripasso (switch off by default) reads again at night the news read by an older version, only once the
    arrears (never read) are done; its rows never go to the sentinel."""
    told = []

    async def fake_alerts(session, redis, rows, *, now):
        told.extend(rows)
        return {"avvisi": 0, "riepilogo": 0}

    monkeypatch.setattr("smtrading.newsllm.job.sentinel_alerts", fake_alerts)
    async with env.sm() as s:
        assert (await settings.load_switches(s))["ripasso"] is False
    old = await _read_by_old_version(env, "Tesla read by r2")
    never = await env.news("Tesla never read", NIGHT - timedelta(days=31), seen=NIGHT - timedelta(days=31))
    await switches(env, recupero=True, sentinella=True)
    await job(env, Clock(NIGHT)).tick()
    news_read = {r.news_id for r in await _rows(env)} - {old}
    assert news_read == {never}  # the arrears; the ripasso is off
    await job(env, Clock(NIGHT + timedelta(minutes=1))).tick()
    assert len([r for r in await _rows(env) if r.news_id == old]) == 1
    await switches(env, ripasso=True)
    await job(env, Clock(NIGHT + timedelta(minutes=2))).tick()
    rows = [r for r in await _rows(env) if r.news_id == old]
    assert len(rows) == 2 and [r.corrente for r in rows] == [False, True]
    rip = (await state(env))["ripasso"]
    assert rip["notte"] == "2026-12-09" and rip["classificate"] == 1 and rip["finito"] is True
    assert told == []
    await job(env, Clock(DAY + timedelta(days=1))).tick()  # daytime: no ripasso
    assert (await state(env))["ripasso"]["classificate"] == 1


async def test_ripasso_waits_while_arrears_remain(env):
    await _read_by_old_version(env, "Tesla read by r2")
    for d in range(20):
        await env.news(f"Tesla never read {d}", NIGHT - timedelta(days=40 + d), seen=NIGHT - timedelta(days=40 + d))
    await switches(env, recupero=True, ripasso=True)
    await job(env, Clock(NIGHT)).tick()
    assert "ripasso" not in (await state(env)) or (await state(env))["ripasso"].get("classificate", 0) == 0


async def _rows(env):
    async with env.sm() as s:
        return list((await s.scalars(select(NewsClassification).order_by(NewsClassification.id))).all())


async def test_a_round_skipped_for_the_busy_card_stays_due(env):
    """The bench holds the card (newsllm.regista): the round gives up at once and is tried again at the next tick,
    not 15 minutes later; the model is not «non raggiungibile»."""
    from smtrading.newsllm import regista

    await switches(env, classificazione=True)
    clock = Clock(DAY)
    j = job(env, clock)
    await env.news("Tesla news 1", DAY - timedelta(hours=1))
    async with regista.banco_esclusivo(env.redis, "modelli-valuta"):
        await j.tick()
    st = await state(env)
    assert await count(env) == 0 and "banco di prova" in st["ultimo_giro"]["esito"]
    assert st["last_round_at"] is None and st["unreachable_since"] is None
    clock.t = DAY + timedelta(minutes=1)
    await j.tick()
    assert await count(env) == 1


async def test_evening_grave_news_go_out_with_the_master_off_and_never_call_the_model(env):
    """E10: the evening message reads the database only (the model never called), once, with its switch on."""
    from smtrading.newsllm import serale
    from smtrading.telegram.models import TelegramOutbox

    evening = datetime(2026, 12, 8, 21, 30, tzinfo=UTC)  # 22:30 in Rome
    nid = await env.news("Coinbase hacked, 17,000 XBT drained", evening - timedelta(hours=2), tags=("COIN",))
    async with env.sm() as s:
        s.add(NewsClassification(news_id=nid, version="v", model="m", esito="ok", simbolo="COIN", tipo="altro",
                                 direzione="negativa", importanza=3, grave_regola=True, corrente=True,
                                 riassunto="Una falla su Coinbase."))
        await s.commit()
    await switches(env, modello=False)
    assert await job(env, Clock(evening)).tick() is None
    assert await job(env, Clock(evening + timedelta(minutes=1))).tick() is None
    assert env.calls == []
    async with env.sm() as s:
        texts = list(await s.scalars(select(TelegramOutbox.text).where(TelegramOutbox.category == serale.CATEGORY)))
    assert len(texts) == 1 and "• COIN: Una falla su Coinbase." in texts[0]
