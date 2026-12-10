"""Migration 0073: `news_classifications` and the `local_llm` connector row, born off; 0074: `avviso_per`."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from smtrading.connectors.models import Connector
from smtrading.newsllm.models import NewsClassification
from smtrading.storico.dati_models import NewsRow


async def test_migration_creates_table_and_connector_off(db_session):
    head = await db_session.scalar(text("SELECT version_num FROM alembic_version"))
    assert head >= "0073"
    conn = await db_session.get(Connector, "local_llm")
    assert conn is not None and conn.enabled is False
    news = NewsRow(link_key="lk-mig", title_key="tk-mig", title="Tesla cut", provider="yahoo",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    db_session.add(NewsClassification(news_id=news.id, version="v1", model="m", esito="ok", tipo="altro"))
    await db_session.flush()
    rows = (await db_session.scalars(select(NewsClassification).where(
        NewsClassification.news_id == news.id))).all()
    assert len(rows) == 1 and rows[0].grave_modello is False and rows[0].classified_at is not None
    db_session.add(NewsClassification(news_id=news.id, version="v1", model="m", esito="ok"))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_avviso_per_only_portafoglio_or_osservazione(db_session):
    news = NewsRow(link_key="lk-mig2", title_key="tk-mig2", title="Tesla cut", provider="yahoo",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    ok = NewsClassification(news_id=news.id, version="v1", model="m", esito="ok", avviso="inviato",
                            avviso_per="osservazione")
    db_session.add(ok)
    await db_session.flush()
    assert ok.avviso_per == "osservazione"
    db_session.add(NewsClassification(news_id=news.id, version="v2", model="m", esito="ok", avviso_per="boh"))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_0076_columns_and_one_current_row_per_news(db_session):
    """0076: riassunto, titoli, simboli, titoli_scartati, corrente; at most one current row per news item."""
    from smtrading.newsllm.models import NewsFact, NewsFactMember, NewsText

    news = NewsRow(link_key="lk-076", title_key="tk-076", title="Tesla cut", provider="finnhub",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    db_session.add(NewsClassification(news_id=news.id, version="v1", model="m", esito="ok", corrente=True,
                                      riassunto="Taglio", titoli=[{"simbolo": "TSLA", "ruolo": "principale",
                                                                    "direzione": "negativa"}],
                                      simboli=["TSLA"], titoli_scartati=1))
    await db_session.flush()
    db_session.add(NewsText(news_id=news.id, testo="Tesla cut its outlook.", fonte="summary", provider="finnhub"))
    fact = NewsFact(simbolo="TSLA", primo_news_id=news.id, prima_at=news.published_at, ultima_at=news.published_at)
    db_session.add(fact)
    await db_session.flush()
    db_session.add(NewsFactMember(news_id=news.id, fatto_id=fact.id, chiave="k", simbolo="TSLA",
                                  published_at=news.published_at, come="primo"))
    await db_session.flush()
    assert fact.n_fonti == 1
    db_session.add(NewsClassification(news_id=news.id, version="v2", model="m", esito="ok", corrente=True))
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_0076_backfill_marks_latest_ok_current(db_session):
    import importlib.util
    from pathlib import Path

    news = NewsRow(link_key="lk-076b", title_key="tk-076b", title="Tesla cut", provider="yahoo",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    t = datetime(2026, 12, 9, tzinfo=UTC)
    from datetime import timedelta
    for i, (v, esito) in enumerate((("v1", "ok"), ("v2", "ok"), ("v3", "errore"))):
        db_session.add(NewsClassification(news_id=news.id, version=v, model="m", esito=esito,
                                          classified_at=t + timedelta(hours=i)))
    await db_session.flush()
    path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0076_news_ripasso.py"
    spec = importlib.util.spec_from_file_location("mig0076", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    await db_session.execute(text(mig.BACKFILL_CURRENT))
    rows = {c.version: c.corrente for c in (await db_session.scalars(select(NewsClassification).where(
        NewsClassification.news_id == news.id))).all()}
    assert rows == {"v1": False, "v2": True, "v3": False}


async def test_0076_backfill_leaves_a_news_item_with_only_errors_not_current(db_session):
    """Review: an item whose only rows are errors made the subquery NULL, and NULL into a NOT NULL column."""
    import importlib.util
    from pathlib import Path

    news = NewsRow(link_key="lk-076e", title_key="tk-076e", title="Bad answer", provider="yahoo",
                   published_at=datetime(2026, 12, 8, 18, tzinfo=UTC))
    db_session.add(news)
    await db_session.flush()
    db_session.add(NewsClassification(news_id=news.id, version="v1", model="m", esito="errore"))
    await db_session.flush()
    path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0076_news_ripasso.py"
    spec = importlib.util.spec_from_file_location("mig0076e", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    await db_session.execute(text(mig.BACKFILL_CURRENT))
    assert await db_session.scalar(select(NewsClassification.corrente).where(
        NewsClassification.news_id == news.id)) is False
