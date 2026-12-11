"""The agents' news tools carry the local model's reading (owner decision of 09/12 22:30): `classificazione` on each
item with a current reading (`corrente`: the latest ok row, whatever its version; a superseded reading never shown),
and `solo_gravi` to ask only the grave ones (rules.final_grave) for some symbols. Since 10/12 (enriched reading):
riassunto, titoli, fatto_id, n_fonti; a search by symbol finds a secondary title too; a fact is shown once."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.marketdata.types import NewsItem
from smtrading.newsllm import agenti
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version
from smtrading.storico import dati
from smtrading.storico.dati_models import NewsRow

NOW = datetime.now(UTC).replace(microsecond=0)


def item(i, headline, hours_ago, url, syms=("TSLA",)):
    return NewsItem(str(i), NOW - timedelta(hours=hours_ago), headline, "a summary", url, "wire", syms)


async def keep(session: AsyncSession, items) -> dict[str, int]:
    """The items kept as SMTrading keeps them; headline → news_items id."""
    await dati.write_news(session, dati.news_rows_of_items("fake", items))
    await session.flush()
    rows = (await session.execute(NewsRow.__table__.select())).all()
    return {r.title: r.id for r in rows}


def card(news_id, version, *, grave_regola=False, grave_modello=False, simbolo="TSLA", esito="ok",
         motivo="Richiamo di veicoli", corrente=True, **kw):
    return NewsClassification(news_id=news_id, version=version, model="m", esito=esito, simbolo_modello=simbolo,
                              simbolo=simbolo, tipo="legale", direzione="negativa", importanza=3,
                              grave_modello=grave_modello, grave_regola=grave_regola, motivo=motivo,
                              corrente=corrente and esito == "ok", **kw)


async def setup(db_url, items, cards) -> None:
    engine = make_engine(db_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        ids = await keep(s, items)
        version = await current_version(s)
        for title, kw in cards.items():
            s.add(card(ids[title], kw.pop("version", version), **kw))
        await s.commit()
    await engine.dispose()


ITEMS = [
    item(1, "Tesla recalls 2 million cars", 1, "https://e.test/recall"),
    item(2, "Tesla opens a new store", 2, "https://e.test/store"),
    item(3, "Tesla sued by regulators", 3, "https://e.test/sued"),
    item(4, "Tesla news nobody read yet", 4, "https://e.test/unread"),
    item(5, "Is Tesla Stock Could Be 22% Below Fair Value?", 5, "https://e.test/opinion"),
]
CARDS = {
    "Tesla recalls 2 million cars": {"grave_regola": True},
    "Tesla opens a new store": {"motivo": "Nuovo negozio"},
    # a superseded reading (a newer one replaced it, here an error-free one of another news): never shown
    "Tesla sued by regulators": {"grave_regola": True, "version": "vecchia|m", "corrente": False},
    "Is Tesla Stock Could Be 22% Below Fair Value?": {"grave_modello": True},  # an opinion piece: not grave
}


async def test_get_news_carries_the_classification(mcp_server, mcp_call):
    await setup(mcp_server.db_url, ITEMS, {k: dict(v) for k, v in CARDS.items()})
    mcp_server.qs.set_news(ITEMS)
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news", {"symbols": ["TSLA"], "limit": 10})
    assert not err, out
    by = {n["headline"]: n for n in out}
    assert by["Tesla recalls 2 million cars"]["classificazione"] == {
        "tipo": "legale", "grave": True, "direzione": "negativa", "motivo": "Richiamo di veicoli",
        "simbolo_verificato": "TSLA", "classificata_at": by["Tesla recalls 2 million cars"]["classificazione"][
            "classificata_at"]}
    assert by["Tesla opens a new store"]["classificazione"]["grave"] is False
    assert "classificazione" not in by["Tesla sued by regulators"]  # only the old version read it
    assert "classificazione" not in by["Tesla news nobody read yet"]
    assert by["Is Tesla Stock Could Be 22% Below Fair Value?"]["classificazione"]["grave"] is False
    assert by["Tesla news nobody read yet"]["summary"] == "a summary"  # the item itself unchanged

    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news",
                              {"symbols": ["tsla"], "solo_gravi": True})
    assert not err, out
    assert [n["headline"] for n in out] == ["Tesla recalls 2 million cars"]
    assert out[0]["classificazione"]["grave"] is True and out[0]["url"] == "https://e.test/recall"
    assert out[0]["symbols"] == ["TSLA"] and out[0]["ts"].endswith("+00:00")
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news",
                              {"symbols": ["AAPL"], "solo_gravi": True})
    assert not err and out == []


async def test_get_news_history_classification_and_grave_filter(mcp_server, mcp_call):
    await setup(mcp_server.db_url, ITEMS, {k: dict(v) for k, v in CARDS.items()})

    async def call(args):
        return await mcp_call(mcp_server.url, mcp_server.token, "get_news_history", args)

    err, out = await call({"symbol": "TSLA"})
    assert not err, out
    by = {n["title"]: n for n in out["items"]}
    assert len(by) == 5
    assert by["Tesla recalls 2 million cars"]["classificazione"]["grave"] is True
    assert by["Tesla opens a new store"]["classificazione"]["motivo"] == "Nuovo negozio"
    assert "classificazione" not in by["Tesla sued by regulators"]
    assert "classificazione" not in by["Tesla news nobody read yet"]

    err, out = await call({"symbol": "TSLA", "solo_gravi": "true"})
    assert not err, out
    assert [n["title"] for n in out["items"]] == ["Tesla recalls 2 million cars"]
    assert out["count"] == 1 and out["truncated"] is False and out["solo_gravi"] is True
    err, out = await call({"solo_gravi": True, "limit": 1})
    assert not err and [n["title"] for n in out["items"]] == ["Tesla recalls 2 million cars"]


async def test_by_rows_matches_a_kept_story_by_link_or_headline(db_session):
    """get_news_world's articles (GDELT or RSS) are matched like get_news' items: by link, else by headline."""
    ids = await keep(db_session, [item(1, "Fed holds rates", 1, "https://e.test/fed", syms=())])
    db_session.add(card(ids["Fed holds rates"], await current_version(db_session), simbolo=None,
                        grave_regola=False))
    await db_session.flush()
    seen = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [dati.news_row("gdelt", "Fed holds rates", "https://e.test/fed", "e.test", seen),
            dati.news_row("gdelt", "Fed holds rates", "https://other.test/x", "other.test", seen),  # same headline
            dati.news_row("gdelt", "Something else", "https://e.test/else", "e.test", seen),
            None]
    out = await agenti.by_rows(db_session, rows)
    assert out[0]["tipo"] == "legale" and out[0]["simbolo_verificato"] is None
    assert out[1] == out[0] and out[2] is None and out[3] is None


async def test_history_finds_a_secondary_title_and_shows_a_fact_once(mcp_server, mcp_call):
    from smtrading.newsllm.models import NewsFact, NewsFactMember

    items = [item(1, "Nvidia wins Microsoft order as AMD loses out", 1, "https://e.test/nv", syms=("NVDA",)),
             item(2, "Microsoft picks Nvidia over AMD for data centers", 2, "https://e.test/nv2", syms=("NVDA",)),
             item(3, "Apple launches a phone", 3, "https://e.test/ap", syms=("AAPL",))]
    titoli = [{"simbolo": "NVDA", "ruolo": "principale", "direzione": "positiva"},
              {"simbolo": "AMD", "ruolo": "concorrente", "direzione": "negativa"}]
    engine = make_engine(mcp_server.db_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        ids = await keep(s, items)
        v = await current_version(s)
        for t in ("Nvidia wins Microsoft order as AMD loses out", "Microsoft picks Nvidia over AMD for data centers"):
            s.add(card(ids[t], v, simbolo="NVDA", riassunto="Commessa a Nvidia, persa da AMD.", titoli=titoli,
                       simboli=["NVDA", "AMD"]))
        f = NewsFact(simbolo="NVDA", primo_news_id=ids[items[1].headline], prima_at=items[1].ts,
                     ultima_at=items[0].ts, n_fonti=2)
        s.add(f)
        await s.flush()
        for it in items[:2]:
            s.add(NewsFactMember(news_id=ids[it.headline], fatto_id=f.id, chiave=it.headline[:60], simbolo="NVDA",
                                 published_at=it.ts, come="simili"))
        await s.commit()
    await engine.dispose()
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_history", {"symbol": "AMD"})
    assert not err, out
    assert [n["title"] for n in out["items"]] == ["Nvidia wins Microsoft order as AMD loses out"]
    c = out["items"][0]["classificazione"]
    assert c["riassunto"] == "Commessa a Nvidia, persa da AMD." and c["titoli"] == titoli
    assert c["n_fonti"] == 2 and c["fatto_id"] == f.id


async def test_history_says_truncated_when_a_fact_fills_the_rows_read(mcp_server, mcp_call):
    """Review: four sources of one fact fill the rows read for limit 1 (n*3+1); an older, different news item of
    the symbol exists: the list is truncated, not complete."""
    from smtrading.newsllm.models import NewsFact, NewsFactMember

    heads = ["Nvidia wins order A", "Nvidia wins order B", "Nvidia wins order C", "Nvidia wins order D"]
    items = [item(i, h, i + 1, f"https://e.test/o{i}", syms=("NVDA",)) for i, h in enumerate(heads)]
    items.append(item(9, "Nvidia names a new CFO", 20, "https://e.test/cfo", syms=("NVDA",)))
    engine = make_engine(mcp_server.db_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        ids = await keep(s, items)
        f = NewsFact(simbolo="NVDA", primo_news_id=ids[heads[-1]], prima_at=items[3].ts, ultima_at=items[0].ts,
                     n_fonti=4)
        s.add(f)
        await s.flush()
        for it in items[:4]:
            s.add(NewsFactMember(news_id=ids[it.headline], fatto_id=f.id, chiave=it.headline, simbolo="NVDA",
                                 published_at=it.ts, come="simili"))
        await s.commit()
    await engine.dispose()
    err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_history", {"symbol": "NVDA", "limit": 1})
    assert not err, out
    assert out["count"] == 1 and out["truncated"] is True
