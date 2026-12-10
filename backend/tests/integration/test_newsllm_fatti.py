"""The same fact told by several sources: deterministic grouping (same normalized title, or same symbol and similar
titles, within 48 h) and the model's confirmation of the doubtful pairs."""

import hashlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from smtrading.newsllm import fatti
from smtrading.newsllm.models import NewsFact, NewsFactMember
from smtrading.storico.dati_models import NewsRow

T = datetime(2026, 12, 9, 12, tzinfo=UTC)


async def _news(s, title, at, provider="yahoo"):
    k = hashlib.sha256(f"{title}|{at.isoformat()}".encode()).hexdigest()
    n = NewsRow(link_key=k, title_key=k, title=title,
                provider=provider, published_at=at, first_seen_at=at)
    s.add(n)
    await s.flush()
    return n


def asker(answer):
    asked = []

    async def confirm(a, b):
        asked.append((a, b))
        return answer
    confirm.asked = asked
    return confirm


async def test_same_title_30h_later_joins_the_fact(db_session):
    a = await _news(db_session, "Fed cuts rates again", T)
    b = await _news(db_session, "FED CUTS RATES AGAIN!", T + timedelta(hours=30), "finnhub")
    fa = await fatti.assign(db_session, a, None, None)
    fb = await fatti.assign(db_session, b, None, None)
    assert fa == fb
    fact = await db_session.get(NewsFact, fa)
    assert fact.n_fonti == 2 and fact.primo_news_id == a.id
    m = await db_session.get(NewsFactMember, b.id)
    assert m.come == "titolo"
    assert await fatti.assign(db_session, b, None, None) == fa  # kept, not counted twice
    assert (await db_session.get(NewsFact, fa)).n_fonti == 2


async def test_same_symbol_similar_titles_join_without_the_model(db_session):
    a = await _news(db_session, "Tesla cuts 2026 delivery outlook on weak demand", T)
    b = await _news(db_session, "Tesla cuts its 2026 delivery outlook on weak EV demand", T + timedelta(hours=2))
    confirm = asker(False)
    fa = await fatti.assign(db_session, a, "TSLA", confirm)
    assert await fatti.assign(db_session, b, "TSLA", confirm) == fa
    assert confirm.asked == [] and (await db_session.get(NewsFactMember, b.id)).come == "simili"


async def test_doubtful_pair_asks_the_model(db_session):
    a = await _news(db_session, "Tesla cuts 2026 delivery outlook on weak demand", T)
    b = await _news(db_session, "Tesla lowers 2026 delivery outlook as demand weakens", T + timedelta(hours=1))
    c = await _news(db_session, "Tesla delivery outlook draws analyst doubts", T + timedelta(hours=1))
    fa = await fatti.assign(db_session, a, "TSLA", None)
    yes = asker(True)
    assert await fatti.assign(db_session, b, "TSLA", yes) == fa
    assert len(yes.asked) == 1 and (await db_session.get(NewsFactMember, b.id)).come == "modello"
    no = asker(False)
    assert await fatti.assign(db_session, c, "TSLA", no) != fa and no.asked
    silent = asker(None)  # the model not answering: a fact of its own
    d = await _news(db_session, "Tesla trims 2026 delivery outlook citing demand", T + timedelta(hours=3))
    assert await fatti.assign(db_session, d, "TSLA", silent) not in (fa,)


async def test_other_symbol_or_beyond_48h_is_another_fact(db_session):
    a = await _news(db_session, "Tesla cuts 2026 delivery outlook on weak demand", T)
    b = await _news(db_session, "Tesla cuts 2026 delivery outlook on weak demand again", T + timedelta(hours=49))
    c = await _news(db_session, "Rivian cuts 2026 delivery outlook on weak demand", T + timedelta(hours=1))
    fa = await fatti.assign(db_session, a, "TSLA", None)
    assert await fatti.assign(db_session, b, "TSLA", None) != fa
    assert await fatti.assign(db_session, c, "RIVN", None) != fa


async def test_an_older_source_becomes_the_first(db_session):
    late = await _news(db_session, "Nvidia wins Microsoft order", T + timedelta(hours=5))
    early = await _news(db_session, "Nvidia wins Microsoft order", T)
    f = await fatti.assign(db_session, late, "NVDA", None)
    assert await fatti.assign(db_session, early, "NVDA", None) == f
    fact = await db_session.get(NewsFact, f)
    assert fact.primo_news_id == early.id and fact.prima_at == T and fact.ultima_at == T + timedelta(hours=5)
    members = (await db_session.scalars(select(NewsFactMember).where(NewsFactMember.fatto_id == f))).all()
    assert len(members) == 2
